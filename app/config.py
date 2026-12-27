"""All settings come from environment variables, with safe local defaults."""
import os

# --- storage -----------------------------------------------------------------
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres@localhost:5432/twiggy")
DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "10"))

# --- web ---------------------------------------------------------------------
PORT = int(os.getenv("PORT", "8000"))
# Render sets RENDER_EXTERNAL_URL for us. It is only used to print the public MCP URL.
PUBLIC_URL = os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or f"http://localhost:{PORT}"
# Genie reaches the MCP server over real HTTP, exactly like Claude or Cursor would.
INTERNAL_MCP_URL = os.getenv("INTERNAL_MCP_URL", f"http://127.0.0.1:{PORT}/mcp")
COOKIE_SECURE = PUBLIC_URL.startswith("https://")

# --- money and safety rules ---------------------------------------------------
HIGH_VALUE_LIMIT = 2000          # rupees; above this the user is asked a second time
CONFIRMATION_TTL_SECONDS = int(os.getenv("CONFIRMATION_TTL_SECONDS", "600"))
MAX_QUANTITY = 50
LIMITS_TTL_MINUTES = 120         # how long "no peanuts, under 300" said in chat stays active

# --- delivery -----------------------------------------------------------------
MINUTES_PER_KM = 3               # 20 km/h door to door in city traffic

# --- order simulator: seconds after placing at which each status starts ---------
SIM_STEPS = {
    "PLACED": 0,
    "ACCEPTED": int(os.getenv("SIM_ACCEPTED_AT", "15")),
    "PREPARING": int(os.getenv("SIM_PREPARING_AT", "60")),
    "OUT_FOR_DELIVERY": int(os.getenv("SIM_OUT_AT", "110")),
    "DELIVERED": int(os.getenv("SIM_DELIVERED_AT", "170")),
}

# --- LLM ----------------------------------------------------------------------
# Any OpenAI-compatible provider works. They are tried in this order; if every one
# fails (rate limit, outage, no key) Genie falls back to the built-in planner.
LLM_PROVIDERS = [
    p for p in (
        {
            "name": "custom",
            "base_url": os.getenv("LLM_BASE_URL", ""),
            "api_key": os.getenv("LLM_API_KEY", ""),
            "model": os.getenv("LLM_MODEL", ""),
        },
        {
            "name": "gemini",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key": os.getenv("GEMINI_API_KEY", ""),
            "model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            "extra": {"reasoning_effort": "low"},       # picking a dish needs little thinking; replies come faster
        },
        {
            "name": "groq",
            "base_url": "https://api.groq.com/openai/v1",
            "api_key": os.getenv("GROQ_API_KEY", ""),
            "model": os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
            "extra": {"reasoning_effort": "low"},
        },
        {
            "name": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": os.getenv("OPENROUTER_API_KEY", ""),
            "model": os.getenv("OPENROUTER_MODEL", ""),
        },
    ) if p["api_key"] and p["base_url"] and p["model"]
]
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "10"))
LLM_COOLDOWN_SECONDS = 60        # after a timeout, skip that provider for this long
LLM_MAX_STEPS = 8                # tool-calling rounds per message
