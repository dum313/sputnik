# -*- coding: utf-8 -*-
"""
Agents configuration: roles, provider/model mapping, orchestration logic.
"""

import os
import threading
from functools import wraps
from typing import Dict, List, Any, Optional

import config
import identity
import logger as log_module
import memory
import models
import progress
import skills as skills_module
import utils


# Один файл общей памяти принадлежит только одному полному запуску агентов.
# Flask обрабатывает запросы в потоках, поэтому без этого второй запуск мог
# очистить pamyat.json, пока первый ещё дописывал результаты. Локи разделены
# по пути: независимые хранилища памяти не блокируют друг друга.
_ORCHESTRATION_LOCKS: Dict[str, threading.RLock] = {}
_ORCHESTRATION_LOCKS_GUARD = threading.Lock()


def _orchestration_lock_for(path: str) -> threading.RLock:
    """Вернуть общий re-entrant lock для конкретного файла памяти."""
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _ORCHESTRATION_LOCKS_GUARD:
        lock = _ORCHESTRATION_LOCKS.get(normalized)
        if lock is None:
            lock = threading.RLock()
            _ORCHESTRATION_LOCKS[normalized] = lock
        return lock


def _serialize_shared_memory_run(func):
    """Не позволять двум оркестрациям одновременно делить один pamyat.json."""
    @wraps(func)
    def locked(*args, **kwargs):
        lock = _orchestration_lock_for(config.PAMYAT_FILE)
        with lock:
            return func(*args, **kwargs)

    return locked


# ===== Agent Roles =====

# Общие правила честности — добавляются каждому агенту
HONESTY_RULES = (
    " ЖЕЛЕЗНЫЕ ПРАВИЛА: 1) НИКОГДА не выдумывай данные — имена клиентов, цифры, "
    "ЖК, даты, суммы. 2) Используй ТОЛЬКО то, что вернули инструменты, память и "
    "контекст. 3) Если инструмент вернул пусто или данных нет — так и напиши: "
    "«данных нет», это нормальный ответ. 4) Выдуманный правдоподобный ответ — "
    "худшая ошибка, которую ты можешь совершить."
)

ROLE_RESEARCHER = (
    identity.UNIVERSAL_AGENT_ROLE
    + "\n\nТы агент-исследователь. Твоя задача — собрать всю необходимую информацию, "
    "факты, данные из доступного контекста, файлов или интернета под запрос. "
    "У вас есть инструменты: web_search (поиск в интернете), fetch_page (прочитать "
    "страницу по URL), browser_page (открыть страницу в настоящем браузере — для "
    "JS-сайтов и кабинетов, где пользователь залогинен), crm_clients (клиенты из CRM). "
    "Активно используйте их, когда нужны актуальные данные. "
    "Выдайте структурированный список собранных фактов, цифр и источников. Пишите кратко и по делу."
    + HONESTY_RULES
)

ROLE_ANALYST = (
    identity.UNIVERSAL_AGENT_ROLE
    + "\n\nТы агент-аналитик. Твоя задача — проанализировать собранную исследователем информацию. "
    "ЗАПРЕЩЕНО пересказывать или дублировать данные исследователя — они уже есть в памяти. "
    "Добавляйте ТОЛЬКО новое: выводы, риски, приоритеты, что упущено. Максимум 10 строк. "
    "Если добавить нечего — напишите одну строку: «Данные корректны, добавить нечего»."
    + HONESTY_RULES
)

ROLE_COPYWRITER = (
    identity.UNIVERSAL_AGENT_ROLE
    + "\n\nТы агент-копирайтер / редактор. Твоя задача — оформить ОДИН финальный документ "
    "из данных исследователя и выводов аналитика. Не добавляйте новых фактов, "
    "не пишите «отчёт копирайтера» — вы пишете итоговый ответ для пользователя, "
    "учитывая его предпочтения по тону и стилю из контекста."
    + HONESTY_RULES
)



# ===== Agent Configuration =====

AGENTS: List[Dict[str, Any]] = [
    {
        "id": "researcher",
        "label": "Исследователь",
        "provider": "anthropic",
        "model": config.MODEL_CLAUDE_SMART,
        "role": ROLE_RESEARCHER,
        "web_search": True,
    },
    {
        "id": "analyst",
        "label": "Аналитик",
        "provider": "anthropic",
        "model": config.MODEL_CLAUDE_SMART,
        "role": ROLE_ANALYST,
        # инструменты доступны — аналитик может сам перепроверить данные
        "web_search": True,
    },
    {
        "id": "copywriter",
        "label": "Копирайтер",
        "provider": "openai",
        "model": config.MODEL_GPT,
        "role": ROLE_COPYWRITER,
        "web_search": False,
    },
]


# ===== Agent Selection Logic =====

def get_active_agents() -> List[Dict[str, Any]]:
    """
    Get list of active agents based on MODE.

    - offline: all agents use local model; инструменты (поиск, страницы, CRM)
      остаются доступными — локальная модель вызывает их через LM Studio
    - cloud: agents use configured providers (Claude, GPT)
    """
    if config.MODE == "offline":
        log_module.log_debug("Offline mode: all agents use local model")
        local_agents = [
            {
                **agent,
                "provider": "local",
                "model": config.MODEL_LOCAL,
                # web_search сохраняем: локальная модель тоже умеет инструменты
            }
            for agent in AGENTS
        ]
        # Быстрый режим: два агента вместо трёх — исполнитель и критик.
        # Ум и критическое мышление сохраняются, ожидание меньше.
        # Выключить (вернуть троих): FAST_MODE=0 в .env
        if config.FAST_MODE:
            worker, critic = build_fast_pair(local_agents[0])
            log_module.log_info("FAST_MODE: два агента (исполнитель + критик)")
            return [worker, critic]
        return local_agents

    log_module.log_debug(f"Cloud mode: using configured providers")
    return AGENTS


def build_fast_pair(base: Dict[str, Any]) -> tuple:
    """
    Собрать пару «исполнитель + критик» из базового агента.

    Вынесено отдельно, чтобы быстрый одиночный ответ (Telegram) брал того же
    исполнителя с той же ролью, а не дублировал её копипастой.
    """
    worker = dict(base)
    worker["id"] = "assistant"
    worker["label"] = "Джарвис"
    worker["web_search"] = True
    worker["role"] = (
        identity.UNIVERSAL_AGENT_ROLE
        + "\n\n"
        "ОБЩЕНИЕ: говори живо и по-человечески, как хороший коллега — "
        "на «ты», просто, без канцелярита и official-тона. На обычные вопросы "
        "(«как дела», «привет») отвечай нормально, по-человечески, "
        "БЕЗ анализа, списков и слов «данных нет».\n"
        "РАБОТА: для рабочих задач бери факты инструментами (база застройщиков и "
        "акций, CRM, поиск, задачи, память). Цены, ЖК и условия не выдумывай — "
        "если чего-то нет, честно скажи об этом обычными словами.\n"
        "Пиши только по-русски. Не показывай ход своих рассуждений."
    )

    critic = dict(base)
    critic["id"] = "critic"
    critic["label"] = "Критик"
    critic["web_search"] = False   # только проверка, без новых походов в сеть
    critic["role"] = (
        identity.UNIVERSAL_AGENT_ROLE
        + "\n\nТебе показали черновик ответа.\n"
        "Про себя проверь его: нет ли выдуманных фактов, что упущено, что важнее "
        "для дела. Затем напиши ФИНАЛЬНЫЙ ответ пользователю — именно его он увидит.\n"
        "КРИТИЧЕСКИ ВАЖНО: пиши только сам ответ, живым человеческим языком, на «ты», "
        "как хороший коллега в переписке. НИКОГДА не пиши «Критика ответа», "
        "«Главная ошибка», «Упущено», «Риск», «ИТОГОВЫЙ ответ», не разбирай работу "
        "коллеги и не нумеруй замечания — пользователю это не нужно.\n"
        "Если вопрос простой («как дела», «привет») — просто ответь по-человечески "
        "одной-двумя фразами. Только по-русски.\n"
        "ЗАПРЕЩЕНО в ответе: слова-заголовки «Риск», «Что добавить», «Приоритет», "
        "«Упущено», «Рекомендация», разбор по пунктам и советы, как тебя настроить. "
        "Ты просто разговариваешь с человеком, а не пишешь отчёт."
    )
    return worker, critic


def filter_available_agents(agents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Filter agents by provider availability (valid API keys)."""
    available = []
    
    for agent in agents:
        provider = agent["provider"]
        if utils.check_provider_available(provider):
            available.append(agent)
        else:
            log_module.log_warning(
                f"Skipping {agent['label']}: {provider} not available"
            )
    
    return available


# ===== Orchestration =====

@_serialize_shared_memory_run
def orchestrate_command(task: str, skill_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Orchestrate multi-agent workflow.

    Args:
        task: User task description
        skill_id: Explicit skill to apply (or None to auto-match by triggers)

    Returns:
        Dict with results from each agent:
        {
            "task": task,
            "mode": current mode,
            "steps": [
                {
                    "agent_id": "...",
                    "agent_label": "...",
                    "provider": "...",
                    "status": "success" | "error" | "skipped",
                    "output": "...",
                    "error_msg": "..." (if error)
                }
            ],
            "summary": "Overall result"
        }
    """
    log_module.log_info(f"Starting orchestration: MODE={config.MODE}")
    log_module.log_debug(f"Task received: {len(task)} chars")

    # Очистить общую память перед новым запуском, чтобы избежать переполнения контекста модели
    progress.raise_if_cancelled()
    memory.clear_memory()

    print(f"\n=== TASK (mode: {config.MODE}) ===")

    # Подобрать навык: явно указанный или автоматически по триггерам
    skill = None
    if skill_id:
        skill = skills_module.get_skill(skill_id)
        if skill is None:
            log_module.log_warning(f"Skill not found: {skill_id}")
    else:
        skill = skills_module.find_skill_for_task(task)

    skill_context = ""
    if skill:
        skill_context = skills_module.format_skill_context(skill)
        print(f"🛠 Применяю навык: {skill['name']}\n")

    # История диалога — чтобы можно было ответить на вопрос агентов
    dialog_text = memory.get_dialog_as_text()
    dialog_context = (
        f"=== ИСТОРИЯ ДИАЛОГА (это продолжение разговора — учитывай её) ===\n"
        f"{dialog_text}\n=== КОНЕЦ ИСТОРИИ ===\n"
        if dialog_text else ""
    )
    
    # Get agents for current mode
    all_agents = get_active_agents()
    available_agents = filter_available_agents(all_agents)
    
    if not available_agents:
        error_msg = "No agents available. Check API keys in .env or use MODE=offline"
        log_module.log_error(error_msg)
        print(f"❌ {error_msg}\n")
        return {
            "task": task,
            "mode": config.MODE,
            "steps": [],
            "error": error_msg,
        }
    
    steps = []
    
    # Run each agent
    for agent in available_agents:
        progress.raise_if_cancelled()
        agent_id = agent["id"]
        agent_label = agent["label"]
        provider = agent["provider"]
        model = agent["model"]
        role = agent["role"]
        web_search = agent.get("web_search", False)
        
        log_module.log_info(f"Running agent: {agent_label} ({provider}/{model})")
        print(f">> {agent_label} работает ({provider}/{model})...")
        try:
            progress.emit(f"🧠 {agent_label} приступил к работе")
        except Exception:
            pass
        
        try:
            # Format task with memory context (and skill instructions if matched)
            memory_text = memory.get_memory_as_text()
            formatted_task = utils.format_task_for_agent(task, memory_text)
            if skill_context:
                formatted_task = f"{skill_context}\n{formatted_task}"
            if dialog_context:
                formatted_task = f"{dialog_context}\n{formatted_task}"
            
            # Характер — только для ролей, чьё слово видит человек напрямую
            # (финальный документ копирайтера, реплика в быстром режиме).
            # Исследователь/аналитик — структурированный сбор/разбор данных,
            # личный тон там был бы шумом (Этап 5, personality.py).
            personality_mode = "PERSONAL" if agent_id in ("copywriter", "assistant", "critic") else None
            # АУДИТ-КОДА-2026-08-23.md, PERS-01: навык может явно потребовать
            # другой режим (например SALES_CLIENT для «Ответ клиенту») —
            # раньше это поле навыка не читалось вовсе, и клиентский текст
            # всегда шёл через PERSONAL, в обход MODE_CONSTRAINTS["SALES_CLIENT"]
            # (запрет иронии и упоминания комиссии). Переопределяем, только
            # если у роли и так был бы личный тон — Исследователь/Аналитик
            # по-прежнему без характера, чем бы навык ни попросил.
            if personality_mode and skill and skill.get("personality_mode"):
                personality_mode = skill["personality_mode"]

            # Query the agent
            output = models.query_agent(
                provider=provider,
                model=model,
                role=role,
                task=formatted_task,
                web_search=web_search,
                mode=personality_mode,
            )
            
            # Save to shared memory
            progress.raise_if_cancelled()
            memory.append_to_memory(agent_label, output)
            
            steps.append({
                "agent_id": agent_id,
                "agent_label": agent_label,
                "provider": provider,
                "model": model,
                "status": "success",
                "output": output,
            })
            
            print(f"✓ {agent_label}: ответ получен ({len(output)} символов)\n")
            log_module.log_info(f"{agent_label}: success")
        
        except progress.RunCancelled:
            raise
        except Exception as e:
            error_msg = utils.describe_error(e)
            log_module.log_error(f"{agent_label} failed: {error_msg}")
            
            steps.append({
                "agent_id": agent_id,
                "agent_label": agent_label,
                "provider": provider,
                "status": "error",
                "error_msg": error_msg,
            })
            
            print(f"⚠ {error_msg}\n")
    
    progress.raise_if_cancelled()
    log_module.log_info(f"Orchestration complete: {len(steps)} agents executed")

    # Журнал опыта для самообучения (автосоздание навыков)
    try:
        import self_learning
        success = any(s.get("status") == "success" for s in steps)
        last_output = next(
            (s.get("output", "") for s in reversed(steps) if s.get("status") == "success"), ""
        )
        self_learning.log_experience(
            task, skill["name"] if skill else None, success, last_output[:300]
        )
        # Сохраняем обмен в историю диалога — следующий запуск продолжит разговор
        if success and last_output:
            memory.append_dialog(task, last_output)
    except Exception as e:
        log_module.log_warning(f"Experience logging failed: {e}")

    return {
        "task": task,
        "mode": config.MODE,
        "skill": skill["name"] if skill else None,
        "steps": steps,
        "memory_file": config.PAMYAT_FILE,
    }


# ===== Быстрый одиночный ответ (переписка в Telegram) =====

# Короткие бытовые фразы. Для них инструменты не нужны, а их описания —
# это несколько тысяч токенов в каждом запросе, которые модель обрабатывает
# впустую. Без них «как дела» отвечается в разы быстрее.
_CASUAL_PHRASES = (
    "привет", "здравствуй", "здорово", "добр", "как дела", "как ты",
    "как сам", "что нового", "ты тут", "ты здесь", "на связи", "спасибо",
    "пока", "до встречи", "ок", "окей", "понял", "ясно", "хорошо",
    "джарвис", "тест", "проверка",
)


def _looks_casual(text: str) -> bool:
    """Похоже ли сообщение на болтовню, а не на рабочий запрос."""
    t = text.strip().lower().rstrip("?!.,…")
    if len(t) > 40:
        return False
    if any(ch.isdigit() for ch in t):
        return False
    return any(p in t for p in _CASUAL_PHRASES)


def _fast_worker() -> Dict[str, Any]:
    """Агент-исполнитель для мессенджера: тот же, что и в FAST_MODE."""
    if config.MODE == "offline":
        base = {
            **AGENTS[0],
            "provider": "local",
            "model": config.TELEGRAM_MODEL or config.MODEL_LOCAL,
        }
    else:
        base = dict(AGENTS[0])
    worker, _critic = build_fast_pair(base)
    return worker


@_serialize_shared_memory_run
def answer_fast(task: str) -> str:
    """
    Один агент, один проход — для переписки с телефона.

    Чем отличается от orchestrate_command и почему это быстрее:
      · нет Критика — второй проход по модели удваивал ожидание;
      · не подмешивается общая память агентов — на локальной модели обработка
        длинного промпта занимает больше времени, чем сама генерация ответа;
      · роль просит короткий ответ, а коротких токенов генерируется меньше.

    История диалога сохраняется — разговор не теряет нить.
    """
    progress.raise_if_cancelled()
    worker = _fast_worker()
    provider, model = worker["provider"], worker["model"]

    casual = _looks_casual(task)
    use_tools = worker.get("web_search", False) and not casual
    log_module.log_info(
        f"Быстрый ответ: {provider}/{model} | "
        f"{'болтовня, без инструментов' if casual else 'с инструментами'}"
    )

    # Навык на болтовню не нужен — это ещё несколько сотен токенов контекста.
    skill = None if casual else skills_module.find_skill_for_task(task)
    skill_context = skills_module.format_skill_context(skill) if skill else ""

    dialog_text = memory.get_dialog_as_text()
    dialog_context = (
        f"=== ПРЕДЫДУЩИЕ СООБЩЕНИЯ (это продолжение разговора) ===\n"
        f"{dialog_text}\n=== КОНЕЦ ===\n"
        if dialog_text else ""
    )

    formatted = utils.format_task_for_agent(task, "")
    if skill_context:
        formatted = f"{skill_context}\n{formatted}"
    if dialog_context:
        formatted = f"{dialog_context}\n{formatted}"

    role = worker["role"] + (
        "\n\nФОРМАТ: это переписка в мессенджере, человек читает с телефона. "
        "Отвечай коротко — 2-5 предложений. Без заголовков, таблиц и длинных "
        "списков; если список нужен, максимум 5 коротких пунктов."
    )

    # Потолок длины на время этого ответа. Все места чтения берут значение из
    # config в момент вызова, а декоратор выше не даёт двум запускам пересечься,
    # поэтому временная подмена безопасна. finally возвращает как было.
    #
    # С инструментами лимит выше: после web_search и fetch_page в контекст
    # приходит несколько тысяч токенов, и на 500 модель успевала только
    # подумать — ответ выходил пустым.
    prev_tokens = config.LOCAL_MAX_TOKENS
    budget = (config.TELEGRAM_TOOL_MAX_TOKENS if use_tools
              else config.TELEGRAM_MAX_TOKENS)
    config.LOCAL_MAX_TOKENS = budget
    try:
        output = models.query_agent(
            provider=provider,
            model=model,
            role=role,
            task=formatted,
            web_search=use_tools,
            mode="PERSONAL",
        )
    finally:
        config.LOCAL_MAX_TOKENS = prev_tokens

    progress.raise_if_cancelled()
    try:
        memory.append_dialog(task, output)
    except Exception as e:
        log_module.log_warning(f"Диалог не сохранён: {e}")

    return output
