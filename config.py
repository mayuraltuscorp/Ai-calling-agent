"""All settings. Values come from the .env file, which must never be committed."""
import re
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent
CALLS = ROOT / "calls"  # transcripts and results; private, not in git
DO_NOT_CALL = CALLS / "do_not_call.txt"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)

    # Phone line and voice (Plivo)
    plivo_auth_id: str = ""
    plivo_auth_token: str = ""
    plivo_from_number: str = ""
    plivo_voice_id: str = "H25SvwivznBqsIx1R7hX"  # Nisha, Indian English; also reads Hindi

    # Who may be called
    live_calls_enabled: bool = False
    live_calls_approved_by: str = ""
    call_all_leads: bool = False  # true: every CRM lead may be called. false: only the numbers in the next line
    live_allowed_numbers: str = ""  # up to 5, comma separated
    call_window_start: int = 10
    call_window_end: int = 19
    max_call_seconds: int = 480
    public_base_url: str = ""  # leave empty to open a temporary address for each call

    # The API for the CRM (crm/service.py)
    agent_key: str = ""
    agent_host: str = "127.0.0.1"  # only programs on the same computer; "0.0.0.0" if the CRM runs in a container
    agent_port: int = 8000

    # Reasoning. The first model answers; the others take over when it is busy or out of quota.
    llm_api_key: str = ""
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_model: str = "qwen/qwen3.8-27b,openai/gpt-oss-120b,openai/gpt-oss-20b"

    # Company CRM
    crm_api_key: str = ""
    crm_base_url: str = "https://crm.altuscorp.in/api/marketplace"
    crm_service: str = ""
    crm_resolutions: str = ""  # comma separated, spelled exactly as in the CRM
    crm_referrer_fields: str = "introducer_name,referred_by,reference_name,ambassador_name"  # lead fields with who referred them, the first filled one counts
    # Lead fields that are filled in after a call, see crm/fields.py. "none": only the note, the resolution and the follow-up
    crm_fill_fields: str = "lead_temperature,last_called_on,bant_b,bant_a,bant_n,bant_t,calling_remarks"
    crm_call_field: str = "ai_call"  # beginning of the name of the lead field that asks for a call, see main.py --watch
    crm_is_test: bool = False  # true only for test leads; allows --crm --chat

    @property
    def resolutions(self) -> list[str]:
        return [name.strip() for name in self.crm_resolutions.split(",") if name.strip()]

    @property
    def referrer_fields(self) -> list[str]:
        return [name.strip() for name in self.crm_referrer_fields.split(",") if name.strip()]

    @property
    def fill_fields(self) -> list[str]:
        return [name.strip() for name in self.crm_fill_fields.split(",") if name.strip()]

    @property
    def allowed_numbers(self) -> list[str]:
        return [n for n in map(normalise_phone, self.live_allowed_numbers.split(",")) if n]


settings = Settings()


def normalise_phone(raw: str | None) -> str | None:
    """+91XXXXXXXXXX, or None if this is not a plausible Indian mobile number."""
    if not raw or re.search(r"[A-Za-z]", raw):
        return None
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return "+91" + digits if len(digits) == 10 and digits[0] in "6789" else None
