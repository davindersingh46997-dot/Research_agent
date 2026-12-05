
from backend.core.config import get_settings
from langfuse.langchain import CallbackHandler
from langfuse import Langfuse, get_client
from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate


def test_langfuse_settings():
    settings = get_settings()

    langfuse = Langfuse(
        public_key=settings.langfuse_public_key.get_secret_value(),
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        base_url=settings.langfuse_base_url
    )

    # Verify Langfuse configuration
    if not settings.langfuse_secret_key or not settings.langfuse_public_key:
        raise ValueError("Langfuse credentials are missing!")

    if not settings.openrouter_api_key:
        raise ValueError("OpenRouter API key is missing!")

    if not settings.openrouter_model:
        raise ValueError("OpenRouter model is missing!")

    # Initialize Langfuse
    langfuse = get_client(public_key=settings.langfuse_public_key.get_secret_value()
                         )
    langfuse_handler = CallbackHandler()

    # Initialize LLM
    llm = ChatOpenAI(
        model=settings.openrouter_model,
        openai_api_key=settings.openrouter_api_key.get_secret_value(),
        openai_api_base="https://openrouter.ai/api/v1"
    )

    # Create chain
    prompt = ChatPromptTemplate.from_template(
        "Tell me a joke about {topic}"
    )

    chain = prompt | llm

    # Execute with Langfuse callback
    response = chain.invoke(
        {"topic": "cats"},
        config={"callbacks": [langfuse_handler]}
    )

    # Flush pending Langfuse events
    langfuse.flush()

    print("Langfuse integration test successful!")
    print("Model response:", response.content)

    return response


if __name__ == "__main__":
    test_langfuse_settings()
