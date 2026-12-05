
import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app


def send_reset_email(recipient, otp):
    config = current_app.config

    username = config["MAIL_USERNAME"]
    password = config["MAIL_PASSWORD"]

    if (
        not username
        or not password
        or password == "DIEN_MAT_KHAU_UNG_DUNG_GOOGLE"
    ):
        raise RuntimeError(
            "Chua dien MAIL_USERNAME hoac MAIL_PASSWORD trong .env."
        )

    message = EmailMessage()

    message["Subject"] = (
        "Mã xác thực đặt lại mật khẩu - Mộc Hán"
    )

    message["From"] = username
    message["To"] = recipient

    message.set_content(
        "Xin chào,\n\n"
        "Bạn đã yêu cầu đặt lại mật khẩu tài khoản "
        "trên hệ thống học tiếng Trung Mộc Hán.\n\n"
        f"Mã xác thực: {otp}\n\n"
        "Mã chỉ được sử dụng một lần và hết hạn sau 10 phút.\n"
        "Vui lòng không chia sẻ mã với người khác.\n\n"
        "Nếu bạn không yêu cầu đặt lại mật khẩu, "
        "hãy bỏ qua email này.\n"
        "Mật khẩu hiện tại của bạn vẫn được giữ nguyên.\n\n"
        "Trân trọng,\n"
        "Hệ thống học tiếng Trung Mộc Hán"
    )

    with smtplib.SMTP(
        config["MAIL_SERVER"],
        config["MAIL_PORT"],
        timeout=20,
    ) as smtp:
        smtp.ehlo()
        smtp.starttls(
            context=ssl.create_default_context()
        )
        smtp.ehlo()
        smtp.login(username, password)
        smtp.send_message(message)
