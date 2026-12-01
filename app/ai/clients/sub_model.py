from app.ai.schemas import AiClientSendRequestResponse
from app.ai.clients.errors import (LLMRequestError,
                                   LLMResponseParseError, LLMBadResponseError)
from app.ai.clients.functions import extract_json
from app.settings import settings, logger
import asyncio
from dataclasses import dataclass
from typing import Any, Optional
from openai import (
    AsyncOpenAI,
    APIConnectionError,
    APITimeoutError,
    OpenAIError,
    NOT_GIVEN,
)


@dataclass
class SubModelClient:
    api_base: str = settings.sub_model_base_url
    api_key: str = settings.sub_model_api_key
    model_name: str = settings.sub_model_name

    max_tokens: int = 768
    temperature: float = 0.0
    request_timeout: float = 100.0
    max_retries: int = 3
    cache_prompt: bool = True
    system_prompt: str = ""

    async def send_request(
        self,
        user_content: Any,
        guided_json: Optional[dict] = None,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
    ) -> AiClientSendRequestResponse:
        """
        Отправляет запрос в локальную модель через
        OpenAI-compatible Chat Completions API.

        Поддерживает structured output, кеширование
        промпта и повторные попытки при ошибках.
        """

        response_format = (
            {
                "type": "json_object",
                "schema": guided_json.get("schema", guided_json),
            }
            if guided_json is not None
            else NOT_GIVEN
        )

        messages = [
            {
                "role": "system",
                "content": (
                    self.system_prompt
                    if system_prompt is None
                    else system_prompt
                ),
            },
            {
                "role": "user",
                "content": user_content,
            },
        ]

        last_error: Optional[Exception] = None

        async with AsyncOpenAI(
            api_key=self.api_key,
            base_url=self.api_base,
            timeout=self.request_timeout,
            max_retries=0,
        ) as async_http_client:

            for attempt in range(1, self.max_retries + 1):
                try:
                    response = await async_http_client.chat.completions.create(
                        model=self.model_name,
                        messages=messages,
                        max_tokens=self.max_tokens,
                        temperature=(
                            self.temperature
                            if temperature is None
                            else temperature
                        ),
                        stream=False,
                        response_format=response_format,
                        extra_body={
                            "cache_prompt": self.cache_prompt,
                        },
                    )

                    if not response.choices:
                        raise LLMBadResponseError(
                            "Модель вернула пустой массив choices"
                        )

                    choice = response.choices[0]

                    if choice.finish_reason != "stop":
                        raise LLMBadResponseError(
                            f"Модель вернула finish_reason="
                            f"{choice.finish_reason}"
                        )

                    raw_output = choice.message.content or ""

                    result = extract_json(raw_output)

                    return AiClientSendRequestResponse(
                        result=result,
                        input_tokens=(
                            response.usage.prompt_tokens
                            if response.usage
                            else 0
                        ),
                        output_tokens=(
                            response.usage.completion_tokens
                            if response.usage
                            else 0
                        ),
                    )

                except APITimeoutError as e:
                    last_error = e

                    logger.warning(
                        "SUB MODEL TIMEOUT | attempt={}/{}".format(
                            attempt,
                            self.max_retries)
                    )

                except (APIConnectionError, OpenAIError) as e:
                    last_error = e

                    logger.warning(
                        "SUB MODEL REQUEST ERROR | attempt={}/{} | error={}".format(
                            attempt,
                            self.max_retries,
                            e)
                    )

                except (LLMBadResponseError, LLMResponseParseError) as e:
                    last_error = e

                    logger.warning(
                        "SUB MODEL RESPONSE ERROR | attempt={}/{} | error={}".format(
                            attempt,
                            self.max_retries,
                            e)
                    )

                if attempt < self.max_retries:
                    await asyncio.sleep(1)

        raise LLMRequestError(
            f"Превышено количество попыток ({self.max_retries})"
        ) from last_error


client = SubModelClient()


if __name__ == "__main__":

    async def main() -> None:
        result = await client.send_request(
            user_content=[{"type": "input_text",
                           "text": "Верни JSON с полем code = 'print(1)'"}],
            guided_json={
                "name": "code_example",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"code": {"type": "string"}},
                    "required": ["code"],
                    "additionalProperties": False,
                },
            }
        )
        print(result)

    asyncio.run(main())
