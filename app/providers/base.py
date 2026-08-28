"""Telephony provider interface so Vobiz and Twilio are interchangeable."""
from abc import ABC, abstractmethod


class TelephonyProvider(ABC):
    name: str = "base"

    @abstractmethod
    def place_call(self, to_number: str, context_id: str | None = None) -> dict:
        """Start an outbound call. context_id lets /answer fetch caller context."""

    @abstractmethod
    def answer_xml(self, ws_host: str, context_id: str | None = None) -> str:
        """XML that bridges the call to the /media-stream websocket."""

    @abstractmethod
    def transfer_xml(self, to_number: str) -> str:
        """XML that transfers the live call to a human agent."""
