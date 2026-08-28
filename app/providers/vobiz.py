"""Vobiz telephony provider (refactored from the original call.py)."""
import json
import requests
from app.config import settings
from app.providers.base import TelephonyProvider


class VobizProvider(TelephonyProvider):
    name = "vobiz"

    def _api(self):
        return f"https://api.vobiz.ai/api/v1/Account/{settings.vobiz_auth_id}/Call/"

    @staticmethod
    def normalize_indian_number(raw: str) -> str:
        raw = raw.strip()
        digits = "".join(c for c in raw if c.isdigit())
        if raw.startswith("+91") and len(digits) == 12:
            return "+" + digits
        if digits.startswith("91") and len(digits) == 12:
            return "+" + digits
        if digits.startswith("0") and len(digits) == 11:
            return "+91" + digits[1:]
        if len(digits) == 10:
            return "+91" + digits
        if raw.startswith("+"):
            return raw
        return "+" + digits if digits else raw

    def place_call(self, to_number: str, context_id: str | None = None) -> dict:
        to_number = self.normalize_indian_number(to_number)
        answer_url = f"{settings.public_base_url}/answer"
        if context_id:
            answer_url += f"?ctx={context_id}"
        payload = {"from": settings.vobiz_from_number, "to": to_number,
                   "answer_url": answer_url, "answer_method": "POST"}
        headers = {"Content-Type": "application/json",
                   "X-Auth-ID": settings.vobiz_auth_id,
                   "X-Auth-Token": settings.vobiz_auth_token}
        r = requests.post(self._api(), headers=headers, data=json.dumps(payload), timeout=15)
        r.raise_for_status()
        return r.json()

    def answer_xml(self, ws_host: str, context_id: str | None = None) -> str:
        q = f"?ctx={context_id}" if context_id else ""
        return (f'<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
                f'  <Stream bidirectional="true" keepCallAlive="true">'
                f'wss://{ws_host}/media-stream{q}</Stream>\n</Response>')

    def transfer_xml(self, to_number: str) -> str:
        return (f'<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
                f'  <Dial>{to_number}</Dial>\n</Response>')
