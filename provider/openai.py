from collections.abc import Sequence
from functools import cached_property
from typing import Any, ClassVar, override

import httpx2

from openai import AsyncOpenAI
from openai.resources.embeddings import AsyncEmbeddings
from openai.types import CreateEmbeddingResponse
from pydantic_ai import Embedder, ModelSettings
from pydantic_ai.embeddings.openai import OpenAIEmbeddingModel
from pydantic_ai.images import ImageGenerationModel
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.providers.openai import OpenAIProvider

from backend.plugin.ai_buddy.dataclasses import ProviderModelSnapshot
from backend.plugin.ai_buddy.enums import AIBuddyProviderType
from backend.plugin.ai_buddy.provider.base import (
    ProviderAdapter,
    ProviderCapabilities,
    normalize_provider_api_host,
)
from backend.plugin.ai_buddy.provider.openai_image import OpenAICompatibleImageGenerationModel
from backend.plugin.ai_buddy.provider.seedream import SeedreamImageGenerationModel, is_seedream_model
from backend.plugin.ai_buddy.utils.model_listing import list_openai_compat_models


class _OrderedEmbeddings(AsyncEmbeddings):
    """保留兼容供应商向量响应中的输入顺序"""

    @override
    async def create(self, **kwargs: Any) -> CreateEmbeddingResponse:
        """
        在 SDK 提取向量前按响应索引排序

        :param kwargs: Embeddings API 参数
        :return:
        """
        response = await super().create(**kwargs)
        response.data.sort(key=lambda item: int(getattr(item, 'index', 0) or 0))
        return response


class _EmbeddingClient(AsyncOpenAI):
    """使用按输入索引排序的向量接口"""

    @cached_property
    def embeddings(self) -> _OrderedEmbeddings:
        """复用当前客户端的传输和鉴权"""
        return _OrderedEmbeddings(self)


async def embed_openai_documents(
    *, model_name: str, base_url: str, api_key: str, texts: Sequence[str]
) -> list[list[float]]:
    """
    调用标准 OpenAI 兼容向量接口

    :param model_name: 向量模型名称
    :param base_url: 不含接口后缀的 API 地址
    :param api_key: API 密钥
    :param texts: 待向量化的文本
    :return:
    """
    async with _EmbeddingClient(base_url=base_url, api_key=api_key, timeout=30, max_retries=0) as client:
        embedder = Embedder(OpenAIEmbeddingModel(model_name, provider=OpenAIProvider(openai_client=client)))
        result = await embedder.embed_documents(texts, settings={'extra_body': {'encoding_format': 'float'}})
        return [[float(value) for value in vector] for vector in result.embeddings]


class OpenAIAdapter(ProviderAdapter):
    """OpenAI Chat 供应商适配器"""

    provider_type: ClassVar[AIBuddyProviderType] = AIBuddyProviderType.openai
    settings_cls: ClassVar[type[ModelSettings]] = OpenAIChatModelSettings
    capabilities: ClassVar[ProviderCapabilities] = ProviderCapabilities(
        excluded_setting_fields=frozenset(),
        supports_image_generation=False,
        image_supported_fields=None,
        extra_response_settings={},
    )

    @classmethod
    def create_model(
        cls,
        *,
        model_name: str,
        api_key: str,
        base_url: str,
        http_client: httpx2.AsyncClient,
    ) -> Model:
        """
        创建 OpenAI Chat 模型实例

        :param model_name: 模型名称
        :param api_key: API 密钥
        :param base_url: API 基础地址
        :param http_client: 共享 HTTP 客户端
        :return:
        """
        return OpenAIChatModel(
            model_name,
            provider=cls._create_provider(api_key=api_key, base_url=base_url, http_client=http_client),
        )

    @classmethod
    def create_image_generation_model(
        cls,
        *,
        model_name: str,
        api_key: str,
        base_url: str,
        http_client: httpx2.AsyncClient,
    ) -> ImageGenerationModel:
        """
        创建 OpenAI Images API 或 Seedream 生图模型

        :param model_name: 模型名称
        :param api_key: API 密钥
        :param base_url: API 基础地址
        :param http_client: 共享 HTTP 客户端
        :return:
        """
        image_model_cls = (
            SeedreamImageGenerationModel if is_seedream_model(model_name) else OpenAICompatibleImageGenerationModel
        )
        return image_model_cls(
            model_name,
            provider=cls._create_provider(api_key=api_key, base_url=base_url, http_client=http_client),
        )

    @classmethod
    def _create_provider(
        cls,
        *,
        api_key: str,
        base_url: str,
        http_client: httpx2.AsyncClient,
    ) -> OpenAIProvider:
        """
        构建 OpenAI Provider

        :param api_key: API 密钥
        :param base_url: API 基础地址
        :param http_client: 共享 HTTP 客户端
        :return:
        """
        return OpenAIProvider(
            openai_client=AsyncOpenAI(
                base_url=normalize_provider_api_host(cls.provider_type, base_url),
                api_key=api_key,
                max_retries=0,
                http_client=http_client,
            )
        )

    @classmethod
    async def list_models(cls, *, api_key: str, api_host: str) -> list[ProviderModelSnapshot]:
        """
        获取 OpenAI 兼容模型列表

        :param api_key: 接口密钥
        :param api_host: 接口地址
        :return:
        """
        return await list_openai_compat_models(provider_type=cls.provider_type, api_key=api_key, api_host=api_host)
