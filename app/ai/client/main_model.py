import asyncio
from app.ai.schemas import AiClientSendRequestResponse
from app.settings import settings, logger
from app.ai.client.errors import (LLMRequestError,
                                  LLMResponseParseError, LLMBadResponseError)
from app.ai.client.functions import extract_json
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
class LLMClient:
    api_base: str = settings.llm_base_url
    api_key: str = settings.llm_api_key
    model_name: str = settings.llm_model_name
    max_tokens: int = 40000
    temperature: float = 0.4
    request_timeout: float = 100.0
    max_retries: int = 3
    system_prompt: str = ""

    async def send_request(
        self,
        user_content: Any,
        guided_json: Optional[dict] = None,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None
    ) -> AiClientSendRequestResponse:
        """
        Отправляет запрос в LLM (Yandex Cloud, Responses API) с retry-логикой
        и обработкой ошибок.

        user_content: строка или список content-блоков (input_text/input_image и т.д.)
        guided_json: JSON-схема для structured output (опционально)
        system_prompt: переопределить системный промпт по умолчанию (опционально)

        Возвращает распарсенный JSON-объект из output_text ответа модели.
        """

        text_format = (
            {"format": {"type": "json_schema", **guided_json}}
            if guided_json is not None
            else NOT_GIVEN
        )

        last_error: Optional[Exception] = None

        async with AsyncOpenAI(
            api_key=self.api_key,
            base_url=self.api_base,
            timeout=self.request_timeout,
            max_retries=0
        ) as async_http_client:
            for attempt in range(1, self.max_retries + 1):
                try:
                    response = await async_http_client.responses.create(
                        model=f"{self.model_name}",
                        instructions=self.system_prompt if system_prompt is None else system_prompt,
                        max_output_tokens=self.max_tokens,
                        temperature=self.temperature if temperature is None else temperature,
                        input=[
                            {
                                "role": "user",
                                "content": user_content,
                            }
                        ],
                        text=text_format,
                        stream=False
                    )

                    if response.status != "completed":
                        error = response.error.message if response.error else response.incomplete_details
                        raise LLMBadResponseError(
                            f"Модель вернула status={
                                response.status}: {error}")

                    raw_output = response.output_text or ""

                    result = extract_json(raw_output)
                    return AiClientSendRequestResponse(
                        result=result,
                        input_tokens=response.usage.input_tokens,
                        output_tokens=response.usage.output_tokens)

                except APITimeoutError as e:
                    last_error = e
                    logger.warning(
                        "Таймаут на попытке {}/{}".format(
                            attempt,
                            self.max_retries))

                except (APIConnectionError, OpenAIError) as e:
                    last_error = e
                    logger.warning(
                        "Ошибка запроса на попытке {}/{}: {}".format(
                            attempt,
                            self.max_retries,
                            e))

                except (LLMBadResponseError, LLMResponseParseError) as e:
                    last_error = e
                    logger.warning(
                        "Ошибка ответа на попытке {}/{}: {}".format(
                            attempt,
                            self.max_retries,
                            e
                        ))

        raise LLMRequestError(
            f"Превышено количество попыток ({self.max_retries})"
        ) from last_error


client = LLMClient()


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
