from app.settings import MOSCOW_TZ
from app.bot.schemas import DateValidation
from datetime import datetime
import re


async def validate_date_pair(date_string: str) -> DateValidation:
    """
    Проверяет формат, календарную корректность и порядок двух дат.
    Отклоняет даты в будущем по московскому времени и возвращает статус проверки с пояснением.
    """
    base_pattern = r'^(\d{2})\.(\d{2})\.(\d{4}) (\d{2})\.(\d{2})\.(\d{4})$'
    match = re.match(base_pattern, date_string)

    if not match:
        return DateValidation(
            validation_status=False,
            status_description="Неверный формат. Нужно: день.месяц.год день.месяц.год")

    d1, m1, y1, d2, m2, y2 = map(int, match.groups())
    current_date = datetime.now(MOSCOW_TZ).replace(tzinfo=None)

    if not (1 <= m1 <= 12):
        return DateValidation(
            validation_status=False,
            status_description=f"Неверный месяц в первой дате: {
                m1:02d}. Месяц должен быть от 01 до 12."
        )

    try:
        date1 = datetime(y1, m1, d1)
    except ValueError:
        if d1 < 1 or d1 > 31:
            msg = f"Неверный день в первой дате: {
                d1:02d}. День должен быть от 01 до 31."
        elif m1 == 2 and d1 > 29:
            msg = f"В феврале не может быть {
                d1:02d} дня. Проверьте високосный год."
        elif m1 in [4, 6, 9, 11] and d1 > 30:
            msg = f"В {m1:02d}-м месяце только 30 дней."
        else:
            msg = f"Некорректная первая дата: {d1:02d}.{m1:02d}.{y1:04d}"

        return DateValidation(
            validation_status=False,
            status_description=msg
        )

    if date1 > current_date:
        return DateValidation(
            validation_status=False,
            status_description=f"Первая дата ({
                date1.strftime('%d.%m.%Y')}) ещё не наступила!"
        )

    if not (1 <= m2 <= 12):
        return DateValidation(
            validation_status=False,
            status_description=f"Неверный месяц во второй дате: {
                m2:02d}. Месяц должен быть от 01 до 12."
        )

    try:
        date2 = datetime(y2, m2, d2)
    except ValueError:
        if d2 < 1 or d2 > 31:
            msg = f"Неверный день во второй дате: {
                d2:02d}. День должен быть от 01 до 31."
        elif m2 == 2 and d2 > 29:
            msg = f"В феврале не может быть {
                d2:02d} дня. Проверьте високосный год."
        elif m2 in [4, 6, 9, 11] and d2 > 30:
            msg = f"В {m2:02d}-м месяце только 30 дней."
        else:
            msg = f"Некорректная вторая дата: {d2:02d}.{m2:02d}.{y2:04d}"

        return DateValidation(
            validation_status=False,
            status_description=msg
        )

    if date2 > current_date:
        return DateValidation(
            validation_status=False,
            status_description=f"Вторая дата ({
                date2.strftime('%d.%m.%Y')}) ещё не наступила!"
        )

    if date2 < date1:
        return DateValidation(
            validation_status=False,
            status_description=(
                f"Вторая дата ({date2.strftime('%d.%m.%Y')}) "
                f"раньше первой ({date1.strftime('%d.%m.%Y')})!"
            )
        )

    return DateValidation(
        validation_status=True,
        status_description="Даты прошли валидацию."
    )
