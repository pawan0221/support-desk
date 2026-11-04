import os
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

# Load variables from .env file
load_dotenv()

def get_llm(temperature: float = 0.0) -> ChatOpenAI:
    """
    Initializes and returns the ChatOpenAI client.
    Uses gpt-4o-mini by default for high speed and cost efficiency.
    """
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key or api_key == "your_openai_api_key_here":
        raise ValueError(
            "OPENAI_API_KEY is not set or still set to placeholder in .env file. "
            "Please add your valid OpenAI API key to .env"
        )
    
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    return ChatOpenAI(
        model=model,
        temperature=temperature,
        api_key=api_key,
    )
