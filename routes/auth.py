import re
from contextlib import closing
import hashlib
import hmac
import secrets
import smtplib
import time

from mail_service import send_reset_email
import pyodbc
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import (
    check_password_hash,
    generate_password_hash,
)

from database import get_connection


auth_bp = Blueprint("auth", __name__)

USERNAME_PATTERN = re.compile(r"[A-Za-z0-9_.-]{3,50}")
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

# Tên bảng và tên khóa chính chỉ lấy từ cấu hình cố định này.
ACCOUNT_TABLES = {
    "student": ("NguoiDung", "MaNguoiDung"),
    "admin": ("QuanTriVien", "MaQuanTriVien"),
}


def valid_email(value):
    return (
        len(value) <= 254
        and EMAIL_PATTERN.fullmatch(value) is not None
    )


def find_account(role, username=None, account_id=None):
    table, id_column = ACCOUNT_TABLES[role]

    if account_id is not None:
        condition = f"[{id_column}] = ?"
        parameter = account_id
    else:
        condition = "[TenDangNhap] = ?"
        parameter = username

    sql = f"""
        SELECT
            [{id_column}],
            [TenDangNhap],
            [ThuDienTu],
            [MatKhauBam],
            [HoTen],
            [DangHoatDong]
        FROM dbo.[{table}]
        WHERE {condition};
    """

    with closing(get_connection()) as connection:
        with closing(connection.cursor()) as cursor:
            cursor.execute(sql, (parameter,))
            row = cursor.fetchone()

    if row is None:
        return None

    return {
        "id": row[0],
        "username": row[1],
        "email": row[2],
        "password_hash": row[3],
        "full_name": row[4],
        "active": bool(row[5]),
        "role": role,
    }


def password_matches(stored_hash, password):
    try:
        return check_password_hash(stored_hash, password)
    except (ValueError, TypeError):
        return False


@auth_bp.before_app_request
def load_account_and_protect_admin():
    """Đọc tài khoản hiện tại và bảo vệ khu vực admin."""
    g.account = None

    if request.endpoint == "static":
        return None

    account_id = session.get("account_id")
    role = session.get("role")

    if account_id is not None and role in ACCOUNT_TABLES:
        try:
            account = find_account(role, account_id=account_id)
        except pyodbc.Error:
            current_app.logger.error(
                "Khong the doc tai khoan tu SQL Server."
            )
            abort(503, description="Database tạm thời không truy cập được.")

        if account is not None and account["active"]:
            current_stamp = hashlib.sha256(
                account["password_hash"].encode("utf-8")
            ).hexdigest()

            if session.get("password_stamp") == current_stamp:
                g.account = account
            else:
                session.clear()
        else:
            session.clear()

    # Chuyển các đường dẫn đăng nhập mẫu cũ sang chức năng thật.
    if request.endpoint == "preview.show":
        group = (request.view_args or {}).get("group")
        page = (request.view_args or {}).get("page")

        if group == "auth":
            destinations = {
                "login": "auth.login",
                "register": "auth.register",
                "admin_login": "auth.admin_login",
                "forgot_password": "auth.forgot_password",
                "reset_password": "auth.forgot_password",
            }

            if page in destinations:
                return redirect(url_for(destinations[page]))

        is_admin_page = group == "admin"
    else:
        # Dùng khi các Blueprint admin được triển khai sau này.
        blueprint_name = request.blueprint or ""
        is_admin_page = (
            blueprint_name == "admin"
            or blueprint_name.startswith("admin.")
            or blueprint_name.startswith("admin_")
        )

    if is_admin_page:
        if g.account is None:
            flash("Bạn cần đăng nhập admin trước.", "error")
            return redirect(url_for("auth.admin_login"))

        if g.account["role"] != "admin":
            abort(403, description="Bạn không có quyền truy cập trang admin.")

    return None


@auth_bp.route("/dang-ky", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        error = None

        if not 2 <= len(full_name) <= 150:
            error = "Họ tên cần từ 2 đến 150 ký tự."
        elif USERNAME_PATTERN.fullmatch(username) is None:
            error = (
                "Tên đăng nhập cần từ 3 đến 50 ký tự, "
                "chỉ gồm chữ không dấu, số, dấu chấm, gạch dưới hoặc gạch ngang."
            )
        elif not valid_email(email):
            error = "Email không hợp lệ hoặc dài quá 254 ký tự."
        elif not 8 <= len(password) <= 128:
            error = "Mật khẩu cần từ 8 đến 128 ký tự."
        elif password != confirm_password:
            error = "Mật khẩu nhập lại không khớp."

        if error is not None:
            flash(error, "error")
            return render_template("auth/register.html"), 400

        password_hash = generate_password_hash(password)

        try:
            with closing(get_connection()) as connection:
                with closing(connection.cursor()) as cursor:
                    cursor.execute(
                        """
                        INSERT INTO dbo.NguoiDung
                            (
                                TenDangNhap,
                                ThuDienTu,
                                MatKhauBam,
                                HoTen
                            )
                        VALUES (?, ?, ?, ?);
                        """,
                        (
                            username,
                            email,
                            password_hash,
                            full_name,
                        ),
                    )

                connection.commit()

        except pyodbc.IntegrityError:
            flash(
                "Tên đăng nhập hoặc email đã được sử dụng.",
                "error",
            )
            return render_template("auth/register.html"), 409

        except pyodbc.Error:
            current_app.logger.error("Loi SQL khi dang ky nguoi hoc.")
            flash(
                "Chưa thể tạo tài khoản. Bạn thử lại sau nhé.",
                "error",
            )
            return render_template("auth/register.html"), 503

        flash("Đăng ký thành công. Bạn hãy đăng nhập.", "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/register.html")



def handle_login(role, template):
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        # Trang dang nhap tuong ung voi tung vai tro
        login_endpoint = (
            "auth.admin_login"
            if role == "admin"
            else "auth.login"
        )

        # Kiem tra du lieu dau vao
        if (
            not username
            or len(username) > 50
            or not 1 <= len(password) <= 128
        ):
            flash("Tên đăng nhập hoặc mật khẩu không đúng.", "error")
            return redirect(url_for(login_endpoint), code=303)

        # Tim tai khoan
        try:
            account = find_account(role, username=username)
        except pyodbc.Error:
            current_app.logger.error("Loi SQL khi dang nhap.")
            flash(
                "Chưa thể đăng nhập. Bạn thử lại sau nhé.",
                "error",
            )
            return redirect(url_for(login_endpoint), code=303)

        # Kiem tra tai khoan va mat khau
        if (
            account is None
            or not account["active"]
            or not password_matches(
                account["password_hash"], password
            )
        ):
            flash("Tên đăng nhập hoặc mật khẩu không đúng.", "error")
            return redirect(url_for(login_endpoint), code=303)

        # Dang nhap thanh cong: giu nguyen co che session
        session.clear()
        session["account_id"] = account["id"]
        session["role"] = role
        session["password_stamp"] = hashlib.sha256(
            account["password_hash"].encode("utf-8")
        ).hexdigest()
        session.permanent = True

        # Chuyen huong theo vai tro
        if role == "admin":
            return redirect(
                url_for("admin_dashboard.index")
            )

        return redirect(url_for("home.index"))

    return render_template(template)


@auth_bp.route("/dang-nhap", methods=["GET", "POST"])
def login():
    return handle_login("student", "auth/login.html")


@auth_bp.route("/admin/dang-nhap", methods=["GET", "POST"])
def admin_login():
    return handle_login("admin", "auth/admin_login.html")


@auth_bp.post("/dang-xuat")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


RESET_REQUEST_MESSAGE = (
    "Nếu tài khoản đủ điều kiện, mã xác thực đã được "
    "gửi đến email. Vui lòng kiểm tra cả thư rác."
)

OTP_EXPIRE_MINUTES = 10
OTP_RESEND_SECONDS = 60
OTP_MAX_REQUESTS_PER_HOUR = 5
OTP_MAX_ATTEMPTS = 5


def reset_otp_hash(account_id, otp, salt):
    """Băm OTP bằng khóa bí mật của ứng dụng."""

    key = current_app.secret_key

    if not key:
        raise RuntimeError("Chua cau hinh SECRET_KEY.")

    if isinstance(key, str):
        key = key.encode("utf-8")

    data = (
        b"moc-han-reset-otp-v1:"
        + str(account_id).encode("ascii")
        + b":"
        + bytes(salt)
        + b":"
        + otp.encode("ascii")
    )

    return hmac.new(
        key,
        data,
        hashlib.sha256,
    ).digest()


def issue_reset_otp(email):
    """Tạo OTP và giới hạn số lần gửi."""

    with closing(get_connection()) as connection:
        with closing(connection.cursor()) as cursor:

            cursor.execute(
                """
                SELECT MaNguoiDung, ThuDienTu
                FROM dbo.NguoiDung WITH (UPDLOCK, ROWLOCK)
                WHERE ThuDienTu = ?
                  AND DangHoatDong = 1;
                """,
                (email,),
            )

            account = cursor.fetchone()

            if account is None:
                return None

            account_id, recipient = account

            # Kiểm tra số lần yêu cầu mã.
            cursor.execute(
                """
                SELECT
                    COUNT(*),
                    COALESCE(
                        SUM(
                            CASE
                                WHEN NgayTao > DATEADD(
                                    SECOND, -60,
                                    SYSUTCDATETIME()
                                )
                                THEN 1 ELSE 0
                            END
                        ),
                        0
                    )
                FROM dbo.MaDatLaiMatKhau
                WHERE MaNguoiDung = ?
                  AND NgayTao > DATEADD(
                      HOUR, -1, SYSUTCDATETIME()
                  );
                """,
                (account_id,),
            )

            hourly_count, recent_count = cursor.fetchone()

            if (
                hourly_count >= OTP_MAX_REQUESTS_PER_HOUR
                or recent_count > 0
            ):
                return None

            # Tạo mã ngẫu nhiên gồm đúng 6 chữ số.
            otp = f"{secrets.randbelow(1000000):06d}"

            salt = secrets.token_bytes(16)

            otp_hash = reset_otp_hash(
                account_id, otp, salt
            )

            # Vô hiệu hóa các mã cũ.
            cursor.execute(
                """
                UPDATE dbo.MaDatLaiMatKhau
                SET NgaySuDung = SYSUTCDATETIME()
                WHERE MaNguoiDung = ?
                  AND NgaySuDung IS NULL;
                """,
                (account_id,),
            )

            # Chỉ lưu bản băm của OTP vào SQL Server.
            cursor.execute(
                """
                INSERT INTO dbo.MaDatLaiMatKhau
                (
                    MaNguoiDung,
                    MaBaoMatBam,
                    MuoiOTP,
                    NgayHetHan,
                    NgayTao,
                    SoLanNhapSai
                )
                VALUES
                (
                    ?, ?, ?,
                    DATEADD(
                        MINUTE, ?,
                        SYSUTCDATETIME()
                    ),
                    SYSUTCDATETIME(),
                    0
                );
                """,
                (
                    account_id,
                    otp_hash,
                    salt,
                    OTP_EXPIRE_MINUTES,
                ),
            )

        connection.commit()

    return recipient, otp


def update_password_with_otp(email, otp, password):
    """Xác thực OTP và cập nhật mật khẩu."""

    with closing(get_connection()) as connection:
        with closing(connection.cursor()) as cursor:

            # Khóa tài khoản trong giao dịch.
            cursor.execute(
                """
                SELECT MaNguoiDung
                FROM dbo.NguoiDung WITH (UPDLOCK, ROWLOCK)
                WHERE ThuDienTu = ?
                  AND DangHoatDong = 1;
                """,
                (email,),
            )

            account = cursor.fetchone()

            if account is None:
                return False

            account_id = account[0]

            # Lấy mã OTP mới nhất còn hiệu lực.
            cursor.execute(
                """
                SELECT TOP (1)
                    MaDatLai,
                    MaBaoMatBam,
                    MuoiOTP,
                    SoLanNhapSai
                FROM dbo.MaDatLaiMatKhau
                WHERE MaNguoiDung = ?
                  AND MuoiOTP IS NOT NULL
                  AND NgaySuDung IS NULL
                  AND NgayHetHan > SYSUTCDATETIME()
                ORDER BY NgayTao DESC, MaDatLai DESC;
                """,
                (account_id,),
            )

            row = cursor.fetchone()

            if row is None:
                return False

            reset_id, stored_hash, salt, attempts = row

            if attempts >= OTP_MAX_ATTEMPTS:
                return False

            submitted_hash = reset_otp_hash(
                account_id, otp, salt
            )

            # Kiểm tra mã xác thực.
            if not hmac.compare_digest(
                bytes(stored_hash),
                submitted_hash,
            ):

                # Tăng số lần nhập sai.
                # Vô hiệu hóa mã khi nhập sai đủ 5 lần.
                cursor.execute(
                    """
                    UPDATE dbo.MaDatLaiMatKhau
                    SET SoLanNhapSai = SoLanNhapSai + 1,
                        NgaySuDung = CASE
                            WHEN SoLanNhapSai + 1 >= ?
                            THEN SYSUTCDATETIME()
                            ELSE NgaySuDung
                        END
                    WHERE MaDatLai = ?;
                    """,
                    (OTP_MAX_ATTEMPTS, reset_id),
                )

                connection.commit()

                return False

            # Băm mật khẩu mới bằng cơ chế hiện tại.
            password_hash = generate_password_hash(
                password
            )

            # Kiểm tra lại thời hạn trước khi sử dụng.
            cursor.execute(
                """
                UPDATE dbo.MaDatLaiMatKhau
                SET NgaySuDung = SYSUTCDATETIME()
                OUTPUT INSERTED.MaDatLai
                WHERE MaDatLai = ?
                  AND NgaySuDung IS NULL
                  AND NgayHetHan > SYSUTCDATETIME()
                  AND SoLanNhapSai < ?;
                """,
                (reset_id, OTP_MAX_ATTEMPTS),
            )

            if cursor.fetchone() is None:
                return False

            # Cập nhật mật khẩu tài khoản.
            cursor.execute(
                """
                UPDATE dbo.NguoiDung
                SET MatKhauBam = ?
                WHERE MaNguoiDung = ?;
                """,
                (password_hash, account_id),
            )

            # Vô hiệu hóa mọi mã còn lại.
            cursor.execute(
                """
                UPDATE dbo.MaDatLaiMatKhau
                SET NgaySuDung = SYSUTCDATETIME()
                WHERE MaNguoiDung = ?
                  AND NgaySuDung IS NULL;
                """,
                (account_id,),
            )

        connection.commit()

    return True


@auth_bp.route(
    "/quen-mat-khau",
    methods=["GET", "POST"]
)
def forgot_password():

    if request.method == "POST":

        email = request.form.get(
            "email", ""
        ).strip().lower()

        if not valid_email(email):

            flash(
                "Bạn hãy nhập email hợp lệ.",
                "error"
            )

            return redirect(
                url_for("auth.forgot_password"),
                code=303,
            )

        now = int(time.time())

        # Kiểm tra thời gian chờ gửi lại mã.
        if now < session.get("reset_send_until", 0):

            flash(
                "Vui lòng chờ 60 giây trước khi gửi lại mã.",
                "info",
            )

            return redirect(
                url_for("auth.forgot_password"),
                code=303,
            )

        # Lưu email đang yêu cầu đặt lại mật khẩu.
        session["reset_email"] = email

        session["reset_send_until"] = (
            now + OTP_RESEND_SECONDS
        )

        try:

            issued = issue_reset_otp(email)

            if issued is not None:

                recipient, otp = issued

                send_reset_email(recipient, otp)

        except (
            pyodbc.Error,
            smtplib.SMTPException,
            OSError,
            RuntimeError,
        ) as error:

            current_app.logger.error(
                "Khong gui duoc ma OTP: %s",
                type(error).__name__,
            )

        # Không tiết lộ email có tồn tại hay không.
        flash(RESET_REQUEST_MESSAGE, "info")

        return redirect(
            url_for("auth.forgot_password"),
            code=303,
        )

    retry_after = max(
        0,
        int(session.get("reset_send_until", 0))
        - int(time.time()),
    )

    return render_template(
        "auth/forgot_password.html",
        reset_email=session.get("reset_email", ""),
        retry_after=retry_after,
    )


@auth_bp.route(
    "/dat-lai-mat-khau",
    methods=["GET", "POST"]
)
def reset_password():

    if request.method == "GET":

        return redirect(
            url_for("auth.forgot_password")
        )

    email = session.get("reset_email", "")

    otp = request.form.get(
        "otp", ""
    ).strip()

    password = request.form.get(
        "password", ""
    )

    confirm_password = request.form.get(
        "confirm_password", ""
    )

    error = None

    # Kiểm tra dữ liệu đầu vào.
    if not valid_email(email):

        error = (
            "Bạn cần yêu cầu mã xác thực trước."
        )

    elif re.fullmatch(r"[0-9]{6}", otp) is None:

        error = (
            "Mã xác thực phải gồm đúng 6 chữ số."
        )

    elif not 8 <= len(password) <= 128:

        error = (
            "Mật khẩu cần từ 8 đến 128 ký tự."
        )

    elif password != confirm_password:

        error = (
            "Mật khẩu nhập lại không khớp."
        )

    if error is not None:

        flash(error, "error")

        return redirect(
            url_for("auth.forgot_password"),
            code=303,
        )

    try:

        updated = update_password_with_otp(
            email,
            otp,
            password,
        )

    except (pyodbc.Error, RuntimeError):

        current_app.logger.error(
            "Loi khi dat lai mat khau bang OTP."
        )

        flash(
            "Chưa thể cập nhật mật khẩu. "
            "Bạn hãy thử lại sau.",
            "error",
        )

        return redirect(
            url_for("auth.forgot_password"),
            code=303,
        )

    if not updated:

        flash(
            "Mã xác thực không đúng, đã hết hạn "
            "hoặc đã vượt quá số lần nhập cho phép. "
            "Bạn có thể yêu cầu mã mới.",
            "error",
        )

        return redirect(
            url_for("auth.forgot_password"),
            code=303,
        )

    # Xóa phiên hiện tại, yêu cầu đăng nhập lại.
    session.clear()

    flash(
        "Đặt lại mật khẩu thành công. "
        "Hãy đăng nhập bằng mật khẩu mới.",
        "success",
    )

    return redirect(
        url_for("auth.login"),
        code=303,
    )

@auth_bp.after_app_request
def protect_password_pages(response):
    if request.endpoint in {
        "auth.forgot_password",
        "auth.reset_password",
    }:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"

    return response