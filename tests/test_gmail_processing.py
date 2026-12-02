import base64

from server.services.gmail.processing import EmailTextCleaner


def test_malformed_html_part_falls_back_to_text_body_without_swallowing_fallback():
    message = {
        "payload": {
            "parts": [
                {"mimeType": "text/html", "body": {"data": "bad"}},
            ]
        },
        "textBody": "plain fallback",
    }

    assert EmailTextCleaner().clean_email_content(message) == "plain fallback"


def test_non_ascii_plain_payload_falls_back_to_text_body():
    message = {
        "payload": {"body": {"data": "é"}},
        "textBody": "plain fallback",
    }

    assert EmailTextCleaner().clean_email_content(message) == "plain fallback"


def test_valid_html_and_plain_base64_payloads_still_decode():
    html_data = base64.urlsafe_b64encode(b"<p>Hello <b>html</b></p>").decode()
    plain_data = base64.urlsafe_b64encode("plain café".encode()).decode()
    cleaner = EmailTextCleaner()

    html_message = {"payload": {"parts": [{"mimeType": "text/html", "body": {"data": html_data}}]}}
    plain_message = {"payload": {"body": {"data": plain_data}}}

    assert cleaner.clean_email_content(html_message) == "Hello\nhtml"
    assert cleaner.clean_email_content(plain_message) == "plain café"
