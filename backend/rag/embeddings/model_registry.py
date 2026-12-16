from backend.rag.embeddings.image_embedder import CLIPImageEmbedder
from backend.rag.embeddings.text_embedder import BGETextEmbedder


class EmbeddingModelRegistry:
    def __init__(
        self,
        *,
        text_embedder: object | None = None,
        image_embedder: object | None = None,
        model_cache_directory: str | None = None,
    ) -> None:
        self._text_embedder = text_embedder
        self._image_embedder = image_embedder
        self._model_cache_directory = model_cache_directory

    @property
    def text(self) -> object:
        if self._text_embedder is None:
            self._text_embedder = BGETextEmbedder(
                cache_directory=self._model_cache_directory
            )
        return self._text_embedder

    @property
    def image(self) -> object:
        if self._image_embedder is None:
            self._image_embedder = CLIPImageEmbedder()
        return self._image_embedder
