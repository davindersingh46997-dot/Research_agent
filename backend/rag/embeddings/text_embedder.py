from collections.abc import Sequence

from backend.rag.errors import EmbeddingModelError


class BGETextEmbedder:
    def __init__(
        self,
        *,
        model_name: str = "BAAI/bge-small-en-v1.5",
        cache_directory: str | None = None,
        batch_size: int = 16,
        expected_dimension: int = 384,
    ) -> None:
        self._model_name = model_name
        self._cache_directory = cache_directory
        self._batch_size = batch_size
        self._expected_dimension = expected_dimension
        self._model = None

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def model_version(self) -> str:
        return self._model_name

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._get_model()
        try:
            encoded = model.encode(
                list(texts),
                batch_size=self._batch_size,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        except Exception as exc:
            raise EmbeddingModelError(
                "The BGE text embedding model could not index the text."
            ) from exc
        return self._validate_vectors(encoded, len(texts))

    def embed_query(self, text: str) -> list[float]:
        vectors = self.embed_documents([text])
        if len(vectors) != 1:
            raise EmbeddingModelError(
                "The BGE text embedding model returned an invalid query vector."
            )
        return vectors[0]

    def _get_model(self) -> object:
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer

                self._model = SentenceTransformer(
                    self._model_name,
                    cache_folder=self._cache_directory,
                    device="cpu",
                )
            except Exception as exc:
                raise EmbeddingModelError(
                    "The BGE text embedding model is unavailable."
                ) from exc
        return self._model

    def _validate_vectors(
        self,
        encoded: object,
        expected_count: int,
    ) -> list[list[float]]:
        try:
            vectors = [
                [float(value) for value in vector]
                for vector in encoded
            ]
        except (TypeError, ValueError) as exc:
            raise EmbeddingModelError(
                "The BGE text embedding model returned invalid vectors."
            ) from exc
        if len(vectors) != expected_count:
            raise EmbeddingModelError(
                "The BGE text embedding model returned an incomplete result."
            )
        for vector in vectors:
            if len(vector) != self._expected_dimension:
                raise EmbeddingModelError(
                    "The BGE text embedding model returned an incompatible dimension."
                )
            if not all(
                value == value and value not in {float("inf"), float("-inf")}
                for value in vector
            ):
                raise EmbeddingModelError(
                    "The BGE text embedding model returned a non-finite vector."
                )
        return vectors
