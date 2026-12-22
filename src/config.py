import os
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

# Load variables from .env file
load_dotenv()

def get_llm(temperature: float = 0.0) -> ChatOpenAI:
    """
    Initializes and returns the ChatOpenAI client.
    Supports OpenAI and OpenAI-compatible providers (such as Groq via OPENAI_BASE_URL).
    """
    load_dotenv(override=True)
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key or api_key == "your_openai_api_key_here":
        raise ValueError(
            "OPENAI_API_KEY is not set or still set to placeholder in .env file. "
            "Please add your valid OpenAI API key to .env"
        )
    
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    base_url = os.getenv("OPENAI_BASE_URL")
    if not base_url and api_key.startswith("gsk_"):
        base_url = "https://api.groq.com/openai/v1"

    kwargs = {
        "model": model,
        "temperature": temperature,
        "api_key": api_key,
    }
    if base_url:
        kwargs["base_url"] = base_url

    return ChatOpenAI(**kwargs)
