__all__ = ["chat_with_model", "create_chat_model"]


def __getattr__(name: str):
    if name not in __all__:
        raise AttributeError(name)
    from backend.models.chat_model import chat_with_model, create_chat_model

    return {
        "chat_with_model": chat_with_model,
        "create_chat_model": create_chat_model,
    }[name]
