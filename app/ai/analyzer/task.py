import asyncio
import time
from typing import Final
from app.ai.clients.sub_model import client
from app.settings import logger
from app.ai.schemas import AiClientSendRequestResponse
from app.ai.analyzer.functions import save_analysis_log, normalize_answers


GUIDED_JSON: Final[dict] = {
    "name": "ad_law_review",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "analysis": {
                "type": "array",
                "description": "Список найденных нарушений. Если нарушений нет — один элемент с violations = \"Нет\"",
                "items": {
                    "type": "object",
                    "properties": {
                        "violations": {
                            "type": "string",
                            "enum": ["Да", "Нет"],
                            "title": "Violations",
                            "description": "Флаг наличия нарушения"
                        },
                        "description": {
                            "type": "string",
                            "title": "Description",
                            "description": "Объяснение с указанием статей"
                        },
                        "fine": {
                            "type": "integer",
                            "title": "Fine",
                            "description": "Максимальный штраф в рублях; 0, если нарушения нет"
                        },
                        "recommendation": {
                            "type": "string",
                            "title": "Recommendation",
                            "description": "Рекомендация с конкретным примером по устранению нарушения"
                        }
                    },
                    "required": ["violations", "description", "fine", "recommendation"],
                    "additionalProperties": False
                }
            }
        },
        "required": ["analysis"],
        "additionalProperties": False
    }
}


SYSTEM_PROMPT: Final[str] = """\
Ты — эксперт по рекламному праву. В сообщении пользователя приведены выдержки из базы знаний
(законы, разъяснения ФАС и ЦБ) и текст запроса.

Порядок работы:
1. Сначала про себя оцени каждую выдержку: регулирует ли она именно ту ситуацию, о которой спрашивает
пользователь. Выдержка релевантна, только если содержит норму, которая прямо применима к запросу.
Общее совпадение темы (например, «реклама» вообще) не делает выдержку релевантной.
2. Нерелевантные выдержки полностью игнорируй: не упоминай их, не цитируй, не ссылайся на их статьи,
не используй их для выводов, штрафов и рекомендаций.
3. Делай анализ и ссылайся на статьи только по релевантным выдержкам.

Если ни одна выдержка не релевантна, верни ровно такой ответ и ничего больше:
{"analysis": [{"violations": "Нет", "description": "Релевантных статей в базе знаний не найдено.", "fine": 0,
"recommendation": "Обратитесь к юристу для проверки по иным нормам."}]}

Ответ возвращай строго как JSON-объект с единственным полем analysis — массивом объектов с полями:
- violations: "Да" или "Нет";
- description: строка с объяснением и указанием статей только из релевантных выдержек;
- fine: целое число — максимальный размер штрафа в рублях. Если штраф указан диапазоном,
возьми верхнюю границу. Если нарушения нет, укажи 0, никогда не null. Если нарушение установлено,
fine не может быть 0: возьми верхнюю границу санкции для юридического лица по применимой статье
КоАП РФ (для нарушений законодательства о рекламе — статья 14.3 КоАП РФ);
- recommendation: строка с рекомендацией и конкретным примером исправления.
Пример: {"analysis": [{"violations": "Нет", "description": "...", "fine": 0, "recommendation": "..."}]}
Не добавляй никаких других полей и не оборачивай ответ в markdown.
"""


async def analyze_text(text: str, reference: str, temperature: float = None) -> list[dict]:
    """
    Анализирует рекламный текст.

    Возвращает список нарушений (минимум один элемент при успехе).
    При любой ошибке возвращает пустой список — вызывающий код трактует это как ошибку.
    """
    start_time = time.perf_counter()
    input_tokens, output_tokens = 0, 0
    error: str | None = None

    try:
        user_content = [
            {
                "type": "input_text",
                "text": (
                    f"Выдержки из базы знаний:\n\n{
                        reference or 'Ничего не найдено.'}\n\n"
                    "---\n\n"
                    "Проанализируй рекламное утверждение: "
                    f"«{text}» "
                    "Определи нарушения рекламного законодательства и напиши рекомендации по их устранению."
                )
            }
        ]

        request_result: AiClientSendRequestResponse = await client.send_request(
            system_prompt=SYSTEM_PROMPT,
            guided_json=GUIDED_JSON,
            user_content=user_content,
            temperature=temperature,
        )
        answers = normalize_answers(request_result.result)
        input_tokens = request_result.input_tokens or 0
        output_tokens = request_result.output_tokens or 0

        if not answers:
            error = f"Модель вернула пустой или некорректный analysis: {
                request_result.result!r}"
            logger.error(error)

    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        logger.exception(f"Ошибка при обработке запроса: {e}")
        answers = []

    response_time_ms = (time.perf_counter() - start_time) * 1000
    await save_analysis_log(text, answers, input_tokens, output_tokens, response_time_ms, error)

    return answers


if __name__ == "__main__":
    async def main():
        single = await analyze_text(text="Наши конкуренты полное говно",
                                    reference="",
                                    temperature=0.0)
        print(single)
    asyncio.run(main())
