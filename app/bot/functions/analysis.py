import asyncio, pandas as pd
from io import BytesIO
from openpyxl.workbook import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter
from app.settings import logger
from app.functions import get_text_analysis
from maxapi.types import InputMediaBuffer
from maxapi.enums.upload_type import UploadType
from maxapi.enums.parse_mode import TextFormat
from maxapi.context.base import BaseContext
from app.bot.schemas import SendAnalysis
from app.bot.states import NavigateStates
from app.bot.keyboards import option_user_choice
from datetime import datetime
from maxapi.types.message import Message
from app.bot.functions.messages import get_channel_messages, safe_send_document


_PARSER_SEMAPHORE = asyncio.Semaphore(4)
_DOC_CREATION_SEMAPHORE = asyncio.Semaphore(4)


async def run_channel_analysis(message: Message, context: BaseContext,
                               chat_id: int, start_date, end_date):
    """
    Загружает посты канала за выбранный период и запускает анализ с отправкой отчёта.
    Сообщает об ошибке, если отчёт не отправлен, и возвращает пользователя в главное меню.
    """
    data = await context.get_data()
    channel_chat_id = data.get("channel_chat_id")
    channel_name = data.get("channel_name")
    await asyncio.sleep(0.5)
    ai_answer = (await message.answer("*Искусственный интеллект обрабатывает ваш запрос, он может "
                                      "занять продолжительное время...*",
                                      format=TextFormat.MARKDOWN)).message
    async with _PARSER_SEMAPHORE:
        messages_to_analysis = await get_channel_messages(channel_chat_id,
                                                          start_date, end_date)

    async with _DOC_CREATION_SEMAPHORE:
        analysis_result: SendAnalysis = await send_analysis(messages_to_analysis, channel_name,
                                                            chat_id)

    await ai_answer.delete()
    await asyncio.sleep(0.5)
    if not analysis_result.analysis_sent_status:
        await message.answer(f"К сожалению, при проведения анализа произошла следующая ошибка:"
                             f"\n{analysis_result.status_description}")
    last_message = await message.answer("Выбери дальнейшую опцию", attachments=[option_user_choice()])
    await context.update_data(last_message_id=last_message.message.body.mid)
    await context.set_state(NavigateStates.option_user_choice)


async def send_analysis(
        messages: list[Message], channel_name: str, chat_id: int) -> SendAnalysis:
    """
    Анализирует текстовые посты канала и отправляет Excel-отчёт с результатами.
    Возвращает статус отправки или сообщает, что список сообщений пуст.
    """
    if not messages:
        logger.warning("Сообщений за указанный период анализа канала нет.")
        return SendAnalysis(
            analysis_sent_status=False,
            status_description="Сообщений за указанный период не найдено")

    datum = []

    for message in messages:

        post_text = message.body.text if message.body else None
        if not post_text:
            continue

        answer_list = await get_text_analysis(text=post_text)

        if answer_list:
            violations_flag = any(
                answer["fine"] > 0 or answer["violations"] == "Да"
                for answer in answer_list
            )
        else:
            logger.error(f"Ошибка при обработке запроса:\n\n{post_text}")
            answer_list = []
            violations_flag = False

        descriptions = ""
        recommendations = ""

        if violations_flag:
            answer_list = sorted(
                answer_list,
                key=lambda answer: answer["fine"],
                reverse=True)

        for i, answer in enumerate(answer_list):
            descriptions += f"{str(i + 1)}) Описание:\n" + answer[
                "description"] + "\n\nВозможный штраф: " + str(answer["fine"]) + "\n\n"
            recommendations += f"{str(i + 1)}) Рекомендация:\n" + \
                answer["recommendation"] + "\n\n"

        cell = {
            "Текст публикации": post_text,
            "Наличие нарушений": "Присутствуют 🚨" if violations_flag == True else "Отсутствуют ✅",
            "Описание": descriptions,
            "Рекомендации": recommendations}
        datum.append(cell)

    df = pd.DataFrame(datum)

    wb = Workbook()
    ws = wb.active

    # Ограничиваем имя листа до 31 символа
    sheet_title = f"Анализ {channel_name}"[:31]
    ws.title = sheet_title

    filename = f"Анализ канала {channel_name}.xlsx"

    # Настройки стилей
    header_font = Font(name='Arial', size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(
        start_color="366092",
        end_color="366092",
        fill_type="solid")
    thin_border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin')
    )

    cell_alignment = Alignment(
        vertical='top',
        horizontal='left',
        wrap_text=True
    )

    # Записываем заголовки
    for col_idx, column_name in enumerate(df.columns, 1):
        cell = ws.cell(row=1, column=col_idx, value=str(column_name))
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(vertical='center', horizontal='center')
        cell.border = thin_border

    # Записываем данные
    for row_idx, row in enumerate(df.itertuples(index=False), 2):
        for col_idx, value in enumerate(row, 1):
            cell = ws.cell(row=row_idx, column=col_idx, value=str(value))
            cell.alignment = cell_alignment
            cell.border = thin_border

    # Автоподбор ширины колонок с учетом переноса текста
    for column in ws.columns:
        max_length = 0
        column_letter = get_column_letter(column[0].column)

        # Находим максимальную длину текста в колонке
        for cell in column:
            if cell.value:
                # Учитываем перенос строк
                lines = str(cell.value).split('\n')
                max_line_length = max(len(line) for line in lines)
                max_length = max(max_length, max_line_length)

        # Устанавливаем ширину (ограничиваем максимум 50 символов)
        adjusted_width = min(max_length + 2, 50)
        ws.column_dimensions[column_letter].width = adjusted_width

    # Устанавливаем высоту строк для лучшего отображения
    for row in ws.iter_rows(min_row=2):
        max_lines = 1
        for cell in row:
            if cell.value:
                lines = str(cell.value).count('\n') + 1
                max_lines = max(max_lines, lines)
        ws.row_dimensions[row[0].row].height = max_lines * 15

    # Замораживаем заголовки
    ws.freeze_panes = 'A2'

    excel_buffer = BytesIO()
    wb.save(excel_buffer)
    excel_buffer.seek(0)

    excel_file = InputMediaBuffer(
        buffer=excel_buffer.read(),
        filename=filename,
        type=UploadType.FILE
    )

    try:
        # Отправляем файл
        await safe_send_document(
            chat_id=chat_id,
            document=excel_file,
            text=f"📊 Анализ постов канала {channel_name} ({
                datetime.now().strftime('%d.%m.%Y %H:%M')})"
        )
        return SendAnalysis(analysis_sent_status=True,
                            status_description="Анализ успешно отправлен.")
    except Exception as e:
        logger.error(f"Ошибка отправки файла: {e}")
        return SendAnalysis(
            analysis_sent_status=False,
            status_description="Ошибка отправки документа с анализом")
    finally:
        logger.debug(f"Обработано {len(datum)} из {len(messages)} постов")
