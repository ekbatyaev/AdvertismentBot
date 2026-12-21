import asyncio
from dateutil.relativedelta import relativedelta
from datetime import datetime, timedelta
from maxapi.exceptions import MaxApiError
from app.schemas import BotChannelInfo
from app.settings import settings, logger, MOSCOW_TZ
from app.ai.functions import load_data
from app.bot.states import NavigateStates, AnalyzeStates
from app.bot.functions.messages import safe_send_document, edit_last_message, send_welcome
from app.bot.functions.analysis import run_channel_analysis
from app.bot.functions.validating import validate_date_pair
from app.bot.functions.channel import get_channel_title, check_bot_channel_permissions, resolve_channel
from app.bot.keyboards import option_user_choice, option_user_go_back, option_user_choose_time_interval
from app.functions import get_text_analysis
from app.bot.schemas import BotPermissions, DateValidation
from maxapi import Router, F
from maxapi.context.base import BaseContext
from maxapi.enums.parse_mode import TextFormat
from maxapi.enums.upload_type import UploadType
from maxapi.types import InputMedia, MessageCreated, MessageCallback, BotStarted
from maxapi.filters.command import CommandStart, Command
from app.database.functions.channel_info.functions import (
    get_channel_by_link,
    is_channel_link,
    normalize_channel_link,
)

# Инициализация путей использования бота
user_router = Router(router_id="user")


@user_router.message_created(Command("secret_admin_statistics_request"))
async def handle_admin_request(event: MessageCreated, context: BaseContext):
    """
    Отправляет сводку по запросам к модели за текущий месяц и файл журнала.
    Если журнал пуст или отсутствует, сообщает, что запросов за месяц ещё не было.
    """
    await asyncio.sleep(0.5)
    now = datetime.now(MOSCOW_TZ).replace(tzinfo=None)
    month = now.strftime("%B").lower()
    file_name = settings.ai_logs_dir / f"{month}_logs_{now.year}.json"
    data = await load_data(file_name)
    if not data:
        await event.message.answer("За текущий месяц запросов ещё не было.")
        return
    summ_input_tokens, summ_output_tokens, summ_mc_time = 0, 0, 0
    for cell in data:
        summ_input_tokens += cell["input_tokens"]
        summ_output_tokens += cell["output_tokens"]
        summ_mc_time += cell["Время ответа в мс"]
    await event.message.answer(
        f"📊 *Cтатистика за последний календарный месяц*" + "\n\n" +
        f"Количество запросов к модели: **{len(data)}**\n" + f"Среднее количество входящих токенов: "
        f"**{summ_input_tokens // len(data)}**\n" +
        f"Среднее количество исходящих токенов: **{
            summ_output_tokens // len(data)}**\n" + f"Среднее время ответа (мс): **{
            summ_mc_time // len(data)}**\n",
        format=TextFormat.MARKDOWN
    )
    try:
        # Отправляем файл
        await safe_send_document(
            chat_id=event.message.recipient.chat_id,
            document=InputMedia(
                str(file_name), type=UploadType.FILE),
            text=f"📊 Статистика постов ({
                datetime.now(MOSCOW_TZ).replace(
                    tzinfo=None).strftime('%d.%m.%Y %H:%M')})"
        )

        await event.message.answer(
            f"Для продолжения работы бота напишите: **/start**",
            format=TextFormat.MARKDOWN)
    except Exception as e:
        logger.error(f"Ошибка: {e}")
        await asyncio.sleep(0.5)
        await event.message.answer("Отправить документ не удалось, попробуйте позже")


@user_router.bot_started()
async def handle_bot_started(event: BotStarted, context: BaseContext):
    """Отправляет приветствие при нажатии кнопки «Начать»."""
    await send_welcome(event, event.chat_id, event.user, context)


@user_router.message_created(CommandStart())
async def handle_start_message(event: MessageCreated, context: BaseContext):
    """Отправляет приветствие в ответ на команду /start."""
    await send_welcome(event, event.message.recipient.chat_id, event.message.sender, context)


@user_router.message_created(F.message.body.text,
                             NavigateStates.option_user_choice)
async def attention_message_to_user(
        event: MessageCreated, context: BaseContext):
    """Просит выбрать пункт меню, если пользователь прислал текст."""
    await asyncio.sleep(0.5)
    await event.message.answer("Пожалуйста, выбери одну из опций выше.")


@user_router.message_callback(F.callback.payload == 'message_check',
                              NavigateStates.option_user_choice)
async def option_message_check(event: MessageCallback, context: BaseContext):
    """Запрашивает текст сообщения и переводит бота в режим ожидания текста для анализа."""
    await asyncio.sleep(0.5)
    logger.info(
        f"Пользователь {
            event.callback.user.user_id} запустил анализ сообщения")
    await event.edit(text="Пришли мне **текст сообщения** 📝",
                     attachments=[option_user_go_back()], format=TextFormat.MARKDOWN)
    await context.set_state(AnalyzeStates.message_analyze)


@user_router.message_callback(F.callback.payload ==
                              'back', AnalyzeStates.message_analyze)
async def back_to_previous_message(event: MessageCallback, context: BaseContext):
    """Возвращает пользователя к приветствию и главному меню."""
    await asyncio.sleep(0.5)
    user = event.callback.user
    username = user.username or user.first_name
    await event.edit(
        text=f"Привет, **{username}**!\n\nЯ являются ботом компании **Systeme Electric**, "
        f"созданным для проверки сообщений на **наличие рекламы.**\n\nБуду рад помочь 🤝",
        attachments=[option_user_choice()], format=TextFormat.MARKDOWN)
    await context.set_state(NavigateStates.option_user_choice)


@user_router.message_created(AnalyzeStates.message_analyze)
async def message_analyze(event: MessageCreated,
                          context: BaseContext):
    """
    Проверяет текст обычного или пересланного сообщения на нарушения рекламного законодательства.
    Показывает результаты с возможными штрафами и рекомендациями, затем возвращает пользователя в главное меню.
    Если текст отсутствует или анализ не удался, сообщает об этом пользователю.
    """
    if event.message.link and event.message.link.type == "forward":
        text = event.message.link.message.text
    elif event.message.body:
        text = event.message.body.text
    else:
        text = None

    if not text or not text.strip():
        await event.message.answer(
            "Пришли **текст** или перешли **текстовое сообщение** 📝",
            format=TextFormat.MARKDOWN
        )
        return

    await edit_last_message(context, text="Пришли мне **текст сообщения** 📝",
                            format=TextFormat.MARKDOWN, attachments=[])
    await asyncio.sleep(0.5)

    ai_answer = (await event.message.answer(
        "*Искусственный интеллект обрабатывает ваш запрос..*",
        format=TextFormat.MARKDOWN)).message

    answer_list = await get_text_analysis(text=text)
    if not answer_list:
        await ai_answer.edit(text="Пожалуйста, попробуйте позже.")
        logger.error(f"Ошибка обработки сообщения: {text}")
        return

    violations_flag = any(
        answer["fine"] > 0 or answer["violations"] == "Да"
        for answer in answer_list
    )

    if violations_flag:
        answer_list = sorted(
            answer_list,
            key=lambda answer: answer["fine"],
            reverse=True)

    descriptions = ""
    for i, answer in enumerate(answer_list):
        descriptions += f"**{str(i + 1)}) Описание:**\n" + answer["description"] + "\n\n**Возможный штраф:** " + str(
            answer["fine"]) + "\n\n**Рекомендация:**\n" + answer["recommendation"] + "\n\n"

    violation_status = "Присутствуют 🚨" if violations_flag else "Отсутствуют ✅"

    try:
        final_answer_to_user = f"**Результаты анализа 🔍**\n\n**Нарушения:** {violation_status}\n\n{descriptions}"
        await ai_answer.edit(text=final_answer_to_user, format=TextFormat.MARKDOWN)

    except (MaxApiError, ValueError) as e:
        logger.error(f"Ошибка: {e}")
        descriptions = ""
        for i, answer in enumerate(answer_list):
            descriptions += f"{str(i + 1)}) Описание:\n" + answer["description"] + "\n\nВозможный штраф: " + str(
                answer["fine"]) + "\n\nРекомендация:\n" + answer["recommendation"] + "\n\n"

        violation_status = "Присутствуют 🚨" if violations_flag else "Отсутствуют ✅"

        final_answer_to_user = f"Результаты анализа 🔍\n\nНарушения: {violation_status}\n\n{descriptions}"
        await ai_answer.edit(text=final_answer_to_user)
    logger.debug(final_answer_to_user)
    logger.info("Обработка запроса пользователя завершена")
    await asyncio.sleep(0.5)
    last_message = await event.message.answer("Выбери дальнейшую опцию",
                                              attachments=[option_user_choice()])
    await context.update_data(last_message_id=last_message.message.body.mid)
    await context.set_state(NavigateStates.option_user_choice)


@user_router.message_callback(F.callback.payload == 'channel_check',
                              NavigateStates.option_user_choice)
async def option_channel_check(event: MessageCallback, context: BaseContext):
    """Запрашивает ссылку на канал MAX и переводит бота в режим ожидания ссылки."""
    await asyncio.sleep(0.5)
    logger.info(
        f"Пользователь {
            event.callback.user.user_id} запустил анализ канала")
    await event.edit(text="Пришли мне **ссылку на канал** в формате **https://max.ru/channel_systeme_electric** 🔗",
                     attachments=[option_user_go_back()], format=TextFormat.MARKDOWN)
    await context.set_state(NavigateStates.get_channel_url)


@user_router.message_callback(F.callback.payload == 'back',
                              NavigateStates.get_channel_url,
                              NavigateStates.get_time_choice)
async def back_to_previous_channel(event: MessageCallback, context: BaseContext):
    """Возвращает пользователя в главное меню из режима проверки канала."""
    await asyncio.sleep(0.5)
    await event.edit(text="Выбери дальнейшую опцию", attachments=[option_user_choice()])
    await context.set_state(NavigateStates.option_user_choice)


@user_router.message_created(F.message.body.text,
                             NavigateStates.get_channel_url)
async def check_bot_rights(event: MessageCreated, context: BaseContext):
    """
    Проверяет ссылку на канал MAX и право бота читать его сообщения.
    Если проверка проходит, сохраняет название и идентификатор канала в контексте и предлагает выбрать период анализа.
    """
    await asyncio.sleep(0.5)
    link = normalize_channel_link(event.message.body.text)
    logger.debug(link)
    if not is_channel_link(link):
        await asyncio.sleep(0.5)
        await event.message.answer("Пожалуйста, пришли мне "
                                   "**ссылку на канал** в формате **https://max.ru/channel_systeme_electric** 🔗",
                                   format=TextFormat.MARKDOWN)
        logger.warning(f"Неправильная ссылка на канал: {link}")
        return

    channel_chat_id = await resolve_channel(link)

    if channel_chat_id is None:
        await asyncio.sleep(0.5)
        await event.message.answer(
            "Я не смог найти **канал** по ссылке. Проверьте "
            "**правильноcть написания ссылки** и сделали ли вы меня **администратором канала**.",
            format=TextFormat.MARKDOWN)
        logger.warning(
            f"Канал не найден или бот не добавлен в его администраторы: {link}")
        return

    channel_info: BotChannelInfo | None = await get_channel_by_link(link)
    channel_title = (channel_info.title
                     if channel_info is not None and channel_info.title
                     else await get_channel_title(channel_chat_id, str(channel_chat_id)))

    check_bot_permissions: BotPermissions = await check_bot_channel_permissions(channel_chat_id)
    if not check_bot_permissions.permission_to_read:
        await asyncio.sleep(0.5)
        await event.message.answer(
            f"У бота нет возможности читать сообщения по причине:\n{
                check_bot_permissions.bot_channel_status}",
            format=TextFormat.MARKDOWN)
        logger.warning(
            f"Бот не имеет прав не чтение сообщений по причине:\n{
                check_bot_permissions.bot_channel_status}")
        return

    await edit_last_message(context,
                            text=f"Канал для анализа:\n{channel_title}")
    await asyncio.sleep(0.5)
    last_message = await event.message.answer("Какой период постов нужно проверить?",
                                              attachments=[option_user_choose_time_interval()])
    await context.update_data(channel_name=channel_title,
                              channel_chat_id=channel_chat_id,
                              last_message_id=last_message.message.body.mid)
    await context.set_state(NavigateStates.get_time_choice)


@user_router.message_callback(F.callback.payload == 'all_posts',
                              NavigateStates.get_time_choice)
async def get_all_timestamp(event: MessageCallback, context: BaseContext):
    """Запускает анализ всех постов канала без ограничения по датам."""
    await asyncio.sleep(0.5)
    await event.edit(
        text=f"Ты выбрал анализ **всех постов** в канале. Он может занять **продолжительное время** ⏱️.",
        attachments=[], format=TextFormat.MARKDOWN)

    await run_channel_analysis(message=event.message, context=context,
                               chat_id=event.message.recipient.chat_id,
                               start_date=None, end_date=None)


@user_router.message_callback(F.callback.payload.in_(
    {"week", "month", "year"}), NavigateStates.get_time_choice)
async def get_exact_timestamp(event: MessageCallback,
                              context: BaseContext):
    """
    Вычисляет границы выбранного периода по московскому времени и
    запускает анализ постов за последнюю неделю, месяц или год.
    """
    await asyncio.sleep(0.5)
    period = event.callback.payload
    end_time = datetime.now(MOSCOW_TZ).replace(tzinfo=None)
    dict_dates = {
        "week": {
            "date": (end_time - timedelta(weeks=1)),
            "message": "Ты выбрал анализ постов за **последнюю неделю**."},
        "month": {
            "date": (end_time - relativedelta(months=1)),
            "message": "Ты выбрал анализ постов за **последний месяц**."
                       "\n\nОн может занять **продолжительное время** ⏱️."},
        "year": {
            "date": (end_time - relativedelta(years=1)),
            "message": "Ты выбрал анализ постов за **последний год**."
                       "\n\nОн может занять **продолжительное время** ⏱️."}
    }
    await event.edit(text=dict_dates[period]["message"], attachments=[], format=TextFormat.MARKDOWN)

    await run_channel_analysis(message=event.message, context=context,
                               chat_id=event.message.recipient.chat_id,
                               start_date=dict_dates[period]["date"], end_date=end_time)


@user_router.message_callback(F.callback.payload ==
                              'interval', NavigateStates.get_time_choice)
async def get_timestamps_interval(
        event: MessageCallback, context: BaseContext):
    """Запрашивает начальную и конечную даты в формате ДД.ММ.ГГГГ и переводит бота в режим ожидания дат."""
    await asyncio.sleep(0.5)
    await event.edit(
        text="Ты выбрал анализ постов **определенного временного промежутка**."
             "\n\nПожалуйста, пришли мне **дату начала** и **дату конца интервала** в формате день.месяц.год ."
             "\n\n**Например:** 08.12.2025 26.12.2025",
        attachments=[option_user_go_back()], format=TextFormat.MARKDOWN)
    await context.set_state(NavigateStates.get_interval)


@user_router.message_callback(F.callback.payload ==
                              'back', NavigateStates.get_interval)
async def back_to_time_choice(event: MessageCallback, context: BaseContext):
    """Возвращает пользователя от ввода дат к выбору периода анализа."""
    await asyncio.sleep(0.5)
    await event.edit(text="Какой период постов нужно проверить?",
                     attachments=[option_user_choose_time_interval()])
    await context.set_state(NavigateStates.get_time_choice)


@user_router.message_created(F.message.body.text, NavigateStates.get_interval)
async def get_interval(event: MessageCreated, context: BaseContext):
    """
    Проверяет введённые даты и запускает анализ постов за указанный период.
    Если даты не проходят проверку, сообщает причину.
    """
    await asyncio.sleep(0.5)
    text = event.message.body.text
    validation_result: DateValidation = await validate_date_pair(text)
    if not validation_result.validation_status:
        await event.message.answer(f"Даты не прошли валидацию по причине:\n{validation_result.status_description}")
        return
    await asyncio.sleep(0.5)
    await edit_last_message(context, text=f"Твой выбранный промежуток: **{text}**",
                            format=TextFormat.MARKDOWN)
    dates = text.split()

    await run_channel_analysis(message=event.message, context=context,
                               chat_id=event.message.recipient.chat_id,
                               start_date=datetime.strptime(
                                   dates[0], "%d.%m.%Y"),
                               end_date=datetime.strptime(dates[1], "%d.%m.%Y"))
