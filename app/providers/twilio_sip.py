"""Twilio provider (SIP / Media Streams -> Azure) + provider factory."""
from app.config import settings
from app.providers.base import TelephonyProvider


class TwilioProvider(TelephonyProvider):
    name = "twilio"

    def place_call(self, to_number: str, context_id: str | None = None) -> dict:
        from twilio.rest import Client
        client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        url = f"{settings.public_base_url}/answer"
        if context_id:
            url += f"?ctx={context_id}"
        call = client.calls.create(to=to_number, from_=settings.twilio_from_number, url=url)
        return {"sid": call.sid, "status": call.status}

    def answer_xml(self, ws_host: str, context_id: str | None = None) -> str:
        q = f"?ctx={context_id}" if context_id else ""
        return (f'<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
                f'  <Connect>\n'
                f'    <Stream url="wss://{ws_host}/media-stream{q}"/>\n'
                f'  </Connect>\n</Response>')

    def transfer_xml(self, to_number: str) -> str:
        return (f'<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
                f'  <Dial>{to_number}</Dial>\n</Response>')


def get_provider() -> TelephonyProvider:
    from app.providers.vobiz import VobizProvider
    if settings.telephony_provider.lower() == "twilio":
        return TwilioProvider()
    return VobizProvider()
