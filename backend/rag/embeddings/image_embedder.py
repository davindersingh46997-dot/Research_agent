from collections.abc import Sequence
from pathlib import Path

from backend.rag.errors import EmbeddingModelError


class CLIPImageEmbedder:
    def __init__(
        self,
        *,
        model_name: str = "ViT-B-32",
        pretrained: str = "laion2b_s34b_b79k",
        batch_size: int = 4,
        expected_dimension: int = 512,
    ) -> None:
        self._model_name = model_name
        self._pretrained = pretrained
        self._batch_size = batch_size
        self._expected_dimension = expected_dimension
        self._model = None
        self._preprocess = None
        self._tokenizer = None

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def model_version(self) -> str:
        return self._pretrained

    def embed_images(self, paths: Sequence[str]) -> list[list[float]]:
        if not paths:
            return []
        model, preprocess, _ = self._get_model()
        try:
            import torch
            from PIL import Image

            vectors: list[list[float]] = []
            for start in range(0, len(paths), self._batch_size):
                batch = []
                for path in paths[start : start + self._batch_size]:
                    with Image.open(Path(path)) as image:
                        batch.append(preprocess(image.convert("RGB")))
                tensor = torch.stack(batch)
                with torch.inference_mode():
                    encoded = model.encode_image(tensor)
                    encoded /= encoded.norm(dim=-1, keepdim=True)
                vectors.extend(self._validate_vectors(encoded.tolist()))
            return vectors
        except EmbeddingModelError:
            raise
        except Exception as exc:
            raise EmbeddingModelError(
                "The CLIP image embedding model could not process images."
            ) from exc

    def embed_query(self, text: str) -> list[float]:
        model, _, tokenizer = self._get_model()
        try:
            import torch

            tokens = tokenizer([text])
            with torch.inference_mode():
                encoded = model.encode_text(tokens)
                encoded /= encoded.norm(dim=-1, keepdim=True)
            vectors = self._validate_vectors(encoded.tolist())
            if len(vectors) != 1:
                raise EmbeddingModelError(
                    "The CLIP text encoder returned an invalid query vector."
                )
            return vectors[0]
        except EmbeddingModelError:
            raise
        except Exception as exc:
            raise EmbeddingModelError(
                "The CLIP text encoder could not process the query."
            ) from exc

    def _get_model(self) -> tuple[object, object, object]:
        if self._model is None:
            try:
                import open_clip

                model, _, preprocess = open_clip.create_model_and_transforms(
                    self._model_name,
                    pretrained=self._pretrained,
                    device="cpu",
                )
                model.eval()
                self._model = model
                self._preprocess = preprocess
                self._tokenizer = open_clip.get_tokenizer(self._model_name)
            except Exception as exc:
                raise EmbeddingModelError(
                    "The CLIP image embedding model is unavailable."
                ) from exc
        return self._model, self._preprocess, self._tokenizer

    def _validate_vectors(self, encoded: object) -> list[list[float]]:
        try:
            vectors = [
                [float(value) for value in vector]
                for vector in encoded
            ]
        except (TypeError, ValueError) as exc:
            raise EmbeddingModelError(
                "The CLIP embedding model returned invalid vectors."
            ) from exc
        for vector in vectors:
            if len(vector) != self._expected_dimension:
                raise EmbeddingModelError(
                    "The CLIP embedding model returned an incompatible dimension."
                )
            if not all(
                value == value and value not in {float("inf"), float("-inf")}
                for value in vector
            ):
                raise EmbeddingModelError(
                    "The CLIP embedding model returned a non-finite vector."
                )
        return vectors
