from functools import lru_cache

from langchain_google_genai import ChatGoogleGenerativeAI

from utils.config import GEMINI_API_KEY

MODELS = {
    "lower": "gemini-3.5-flash-lite",
    "medium": "gemini-3.8-flash",
    "high": "gemini-3.8-flash",
}


@lru_cache(maxsize=None)  # build each model client once and reuse it
def pick_llm(Level: str):
    """
    Function to pick the appropriate LLM based on the specified level.

    Args:
        Level (str): The level of the LLM to be picked. Can be "lower", "medium", or "high".

    Returns:
        ChatGoogleGenerativeAI: The selected chat model.
    """
    model = MODELS.get(Level.lower())
    if model is None:
        raise ValueError(f"Unsupported Level: {Level}. Use one of {list(MODELS)}.")
    # flash-lite uses fixed sampling and ignores temperature (it only emits a warning)
    kwargs = {} if "lite" in model else {"temperature": 0}
    # Fail fast: the default retries back off for minutes when the free-tier quota (429) is hit
    return ChatGoogleGenerativeAI(
        model=model, google_api_key=GEMINI_API_KEY, max_retries=2, timeout=60, **kwargs
    )


if __name__ == "__main__":
    for level in MODELS:
        print(level, "->", pick_llm(level).invoke("What is the capital of France? One word.").text)
