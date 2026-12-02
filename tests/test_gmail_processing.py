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
