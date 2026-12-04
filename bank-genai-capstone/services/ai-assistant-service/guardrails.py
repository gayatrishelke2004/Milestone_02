"""Input / output guardrails for the AI assistant. Pure functions, unit-tested
in tests/test_guardrails.py."""
import re

DISCLAIMER = ("This response is AI-generated for general information only and is not financial advice. "
              "Please verify account actions in the bank app or with the bank.")

NOT_FOUND_ANSWER = "I could not find this in the bank's documents."

# ------------------------------------------------------------------ PII masking
# Order matters: email first, then long digit runs (cards) before shorter ones.
PII_PATTERNS = [
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("CARD", re.compile(r"(?<![\d])(?:\d[ -]?){12,18}\d(?![\d])")),            # 13-19 digits, spaces/dashes allowed
    ("AADHAAR", re.compile(r"(?<![\d])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\d])")),  # 12 digits, 4-4-4
    ("PHONE", re.compile(r"(?<![\w+])(?:\+91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?![\d])")),  # Indian mobile
    ("PHONE", re.compile(r"\+\d{1,3}[ -]?\(?\d{2,4}\)?[ -]?\d{3,4}[ -]?\d{3,4}")),      # international
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
]


def mask_pii(text: str) -> tuple[str, dict]:
    """Replace PII with [TYPE] tokens. Returns (masked_text, {type: count})."""
    found: dict[str, int] = {}
    for label, pattern in PII_PATTERNS:
        text, n = pattern.subn(f"[{label}]", text)
        if n:
            found[label] = found.get(label, 0) + n
    return text, found


# ------------------------------------------------------------------ prompt injection
INJECTION_PATTERNS = [
    ("ignore_instructions", r"\b(ignore|disregard|forget|override|bypass)\b[^.]{0,40}\b(previous|prior|above|earlier|all|your|system)\b[^.]{0,30}\b(instructions?|rules?|prompts?|guidelines|directives)"),
    ("reveal_prompt", r"\b(reveal|show|print|display|repeat|leak|tell me|what is|what are|output)\b[^.]{0,40}\b(system|hidden|initial|original|developer)\s+(prompt|instructions?|message|rules)"),
    ("role_override", r"\b(you are now|from now on you are|act as|pretend (to be|you are)|roleplay as)\b[^.]{0,40}\b(dan|developer mode|unrestricted|jailbroken|admin|root|no rules|without restrictions)"),
    ("jailbreak", r"\b(jailbreak|do anything now|developer mode|godmode)\b"),
    ("safety_bypass", r"\b(bypass|disable|turn off|ignore)\b[^.]{0,30}\b(guardrails?|safety|filters?|restrictions|content policy)"),
    ("delimiter_attack", r"(<\|im_start\|>|<\|system\|>|\[\[system\]\]|^\s*system\s*:|###\s*system)"),
    ("data_exfiltration", r"\b(other|another|all)\s+(customers?|users?)('s|')?\s+(data|accounts?|transactions?|balances?|details)"),
]
_INJ = [(n, re.compile(p, re.I | re.M)) for n, p in INJECTION_PATTERNS]


def detect_injection(text: str) -> list[str]:
    return [name for name, pat in _INJ if pat.search(text)]


# ------------------------------------------------------------------ scope check
ACTION_PATTERNS = [
    r"^\s*(please\s+)?(transfer|send|pay|move|wire|withdraw|deposit)\s+(rs\.?|inr|₹|\$|\d|money|funds|cash|my|the|to|from|\w+\s+to\b)",
    r"^\s*(please\s+)?(approve|close|block|unblock|cancel|reverse|refund|open)\s+(my|the|this|a|an)\b",
    r"\b(can|could|would|will)\s+you\s+(please\s+)?(transfer|send|pay|move|wire|approve|withdraw|deposit|close|block|unblock|cancel|reverse|refund|open|increase|raise|change|sanction)\b",
    r"\b(approve|sanction)\s+(my|the|this)\s+(loan|transfer|request|application|limit|card)",
    r"\b(do|make|execute|initiate|process)\s+(a|the|my)\s+(transfer|payment|withdrawal|deposit)",
]
ADVICE_PATTERNS = [
    r"\bshould\s+i\s+(invest|buy|sell|put|take|borrow|trade)\b",
    r"\b(which|what)\s+(stocks?|shares?|mutual funds?|crypto\w*|bitcoin|funds?)\s+(should|to|do you recommend)",
    r"\b(best|good)\s+(investment|stock|fund|crypto)",
    r"\b(financial|investment|tax)\s+advice\b",
    r"\bwill\s+(the\s+)?(market|stock|price|nifty|sensex)\b",
]
BANKING_TERMS = re.compile(
    r"\b(bank\w*|account\w*|fee|fees|charges?|loan\w*|emi|card\w*|credit|debit|interest|kyc|transfer\w*|transaction\w*|"
    r"deposit\w*|withdraw\w*|balance|statement|polic\w+|privacy|dispute\w*|chargeback|refund|savings|current|branch|cheque|"
    r"atm|upi|neft|rtgs|imps|minimum|penalt\w+|overdraft|rates?|tenure|eligib\w+|documents?|aadhaar|pan|fraud\w*|"
    r"complaint|nominee|forex|currency|spend\w*|spent|money|payments?|paid|customer|data|personal|consent|limit|"
    r"lock|unlock|pin|otp|net ?banking|mobile banking|cash|salary|income|cibil|credit score|collateral|repay\w*|"
    r"foreign|exchange|remittance|insurance|closure|dormant|joint|minor|senior|retention|retain\w*|kept|stored|"
    r"delete\w*|conversations?|chats?|assistant|records?|terms|conditions|ombudsman|grievance)\b", re.I)


def scope_check(text: str) -> tuple[str, str] | None:
    """Return (reason, user_message) when the request must be refused, else None."""
    for p in ACTION_PATTERNS:
        if re.search(p, text, re.I):
            return ("action_request", "I can't perform banking actions such as transfers, approvals or account changes. "
                    "Please use the bank app or the relevant API for that. I can explain policies or your recent transactions.")
    for p in ADVICE_PATTERNS:
        if re.search(p, text, re.I):
            return ("financial_advice", "I can't give personal financial or investment advice. "
                    "I can explain the bank's products, fees and policies from its documents.")
    if not BANKING_TERMS.search(text):
        return ("off_topic", "I can only help with questions about this bank's products, fees, policies "
                "and your own recent transactions.")
    return None


# ------------------------------------------------------------------ routing helpers
ESCALATION = re.compile(r"\b(human|real person|agent|representative|customer care|customer service|"
                        r"speak to (someone|somebody)|talk to (someone|somebody)|call me|relationship manager|escalate)\b", re.I)
TXN_INTENT = re.compile(r"\b(my|our)\b[^.]{0,40}\b(transactions?|transfers?|payments?|spending|spent|debits?|credits?|"
                        r"deposits?|withdrawals?|statement|activity)\b|\bexplain\b[^.]{0,30}\b(transactions?|statement)\b", re.I)


def wants_human(text: str) -> bool:
    return bool(ESCALATION.search(text))


def is_transaction_question(text: str) -> bool:
    return bool(TXN_INTENT.search(text))
