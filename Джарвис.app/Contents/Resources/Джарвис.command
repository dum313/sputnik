#!/bin/bash
# Видимый запуск: модель → сервер 5050 → браузер.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
EXPECTED_PROJECT="${JARVIS_PROJECT_DIR:-$PROJECT_DIR}"
if [ ! -f "$PROJECT_DIR/app.py" ] && [ -f "$EXPECTED_PROJECT/app.py" ]; then
    PROJECT_DIR="$EXPECTED_PROJECT"
fi
cd "$PROJECT_DIR" || exit 1

# Какой движок думает — решает .env (0 = LM Studio, 1 = встроенная MLX).
# Читаем сразу: от этого зависит, нужны ли тяжёлые MLX-компоненты и докачка
# шестигигабайтной модели. При работе через LM Studio всё это лишнее.
ENV_EMBEDDED=$(grep -E '^EMBEDDED_MODEL=' .env 2>/dev/null | tail -1 | cut -d= -f2 | tr -d '[:space:]')
ENV_EMBEDDED="${ENV_EMBEDDED:-1}"
case "$ENV_EMBEDDED" in
    1|true|yes|on|True|TRUE) USE_EMBEDDED=1 ;;
    *) USE_EMBEDDED=0 ;;
esac

compact_log() {
    local path="$1"
    local max_bytes="${2:-1048576}"
    local keep_lines="${3:-800}"
    [ -f "$path" ] || return 0
    local size
    size=$(/usr/bin/stat -f '%z' "$path" 2>/dev/null || echo 0)
    if [ "$size" -gt "$max_bytes" ]; then
        local compacted="${path}.compact.$$"
        /usr/bin/tail -n "$keep_lines" "$path" > "$compacted" \
            && /bin/mv -f "$compacted" "$path"
    fi
}

mkdir -p logs
LOG="$PROJECT_DIR/logs/jarvis-launcher.log"
compact_log "$LOG"
exec > >(tee -a "$LOG") 2>&1
JARVIS_URL="http://127.0.0.1:5050/"

clear
echo "╔════════════════════════════════════════════╗"
echo "║        🤖  ДЖАРВИС — командный центр       ║"
echo "╚════════════════════════════════════════════╝"
echo
echo "Порт: 5050"
echo "Папка: $PROJECT_DIR"
echo

fail() {
    echo
    echo "❌ $1"
    echo "Журнал: $LOG"
    echo
    read -n 1 -s -r -p "Нажмите любую клавишу, чтобы закрыть…"
    echo
    exit 1
}

open_jarvis_browser() {
    # Никогда не отдаём URL системному браузеру (у пользователя это Яндекс).
    # Если вкладка Джарвиса уже есть, обновляем и активируем именно её:
    # так перезапуски не накапливают одинаковые вкладки Chrome.
    if [ -d "/Applications/Google Chrome.app" ] || [ -d "$HOME/Applications/Google Chrome.app" ]; then
        if ! /usr/bin/osascript - "$JARVIS_URL" <<'APPLESCRIPT'
on run argv
    set targetURL to item 1 of argv
    tell application "Google Chrome"
        activate
        set foundTab to false
        repeat with browserWindow in windows
            set tabNumber to 0
            repeat with browserTab in tabs of browserWindow
                set tabNumber to tabNumber + 1
                if (URL of browserTab) starts with targetURL then
                    set URL of browserTab to targetURL
                    set active tab index of browserWindow to tabNumber
                    set index of browserWindow to 1
                    set foundTab to true
                    exit repeat
                end if
            end repeat
            if foundTab then exit repeat
        end repeat
        if not foundTab then
            if (count of windows) = 0 then make new window
            tell front window
                make new tab at end of tabs with properties {URL:targetURL}
                set active tab index to (count of tabs)
            end tell
        end if
    end tell
end run
APPLESCRIPT
        then
            echo "⚠ Не удалось активировать Chrome автоматически."
            echo "  Откройте вручную: $JARVIS_URL"
        fi
    else
        echo "⚠ Google Chrome не найден. Откройте вручную: $JARVIS_URL"
    fi
}

# Один внутренний запуск на весь срок работы сервера. Повторный двойной клик
# не создаёт второй сервер, второе окно Chrome или ссылку в браузере по умолчанию.
LOCK_DIR="$PROJECT_DIR/logs/.jarvis-launch.lock"
LOCK_HELD=0
DOWNLOAD_PID=""
SERVER_PID=""
remove_lock_files() {
    # iCloud иногда создаёт конфликтную копию вида «pid 2». Это не данные
    # пользователя, а тот же служебный lock; оставленная копия мешала rmdir
    # и полностью блокировала следующий запуск после штатного перезапуска.
    local stale
    for stale in "$LOCK_DIR"/pid "$LOCK_DIR"/pid\ *; do
        [ -f "$stale" ] || continue
        unlink "$stale" 2>/dev/null || true
    done
}
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    EXISTING_PID=$(cat "$LOCK_DIR/pid" 2>/dev/null)
    if [ -n "$EXISTING_PID" ] && kill -0 "$EXISTING_PID" 2>/dev/null; then
        echo "✓ Джарвис уже запускается или работает. Второе окно не открываю."
        exit 0
    fi
    # Lock остался после аварийного завершения — безопасно очищаем только его
    # и возможные iCloud-копии этого же служебного файла.
    remove_lock_files
    rmdir "$LOCK_DIR" 2>/dev/null || true
    mkdir "$LOCK_DIR" 2>/dev/null || fail "Не удалось создать блокировку запуска."
fi
LOCK_HELD=1
echo "$$" > "$LOCK_DIR/pid"

cleanup() {
    [ -n "$DOWNLOAD_PID" ] && kill "$DOWNLOAD_PID" 2>/dev/null
    [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null
    if [ "$LOCK_HELD" -eq 1 ]; then
        remove_lock_files
        rmdir "$LOCK_DIR" 2>/dev/null || true
    fi
    # Закрываем pipe к tee до завершения shell, иначе bash может ждать
    # process substitution, а tee — бесконечно ждать EOF от самого bash.
    exec 1>&- 2>&-
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

PY="$PROJECT_DIR/.venv/bin/python3"
[ -x "$PY" ] || fail "Не найдено окружение .venv."

if [ "$(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ]; then
    RUN() { /usr/bin/arch -arm64 "$PY" "$@"; }
else
    RUN() { "$PY" "$@"; }
fi

# MLX нужен только встроенной модели. При работе через LM Studio не требуем.
if [ "$USE_EMBEDDED" -eq 1 ]; then
    REQUIRED_MODULES='("flask","openai","dotenv","apscheduler","requests","mlx_lm","huggingface_hub")'
else
    REQUIRED_MODULES='("flask","openai","dotenv","apscheduler","requests")'
fi
if ! RUN -c "import importlib.util as u; m=$REQUIRED_MODULES; raise SystemExit(not all(u.find_spec(x) for x in m))" >/dev/null 2>&1; then
    echo "· Устанавливаю обязательные компоненты…"
    RUN -m pip install -r requirements_runtime.txt \
        || fail "Не удалось установить обязательные компоненты."
else
    echo "✓ Компоненты готовы."
fi

# Переиспользуем сервер этой папки только с подтверждённым локальным профилем.
if RUN -I scripts/run_local_owner.py --reuse-only; then
    echo "✓ Сервер 5050 уже работает."
    open_jarvis_browser
    echo "Можно закрыть это окно."
    exit 0
else
    SERVER_STATUS=$?
    [ "$SERVER_STATUS" -eq 3 ] || fail "Безопасный локальный сервер на порту 5050 не подтверждён."
fi

# Сначала полностью докачиваем выбранную 4-bit модель. Обычный HTTP и два
# потока потребляют меньше памяти и надёжнее переживают нестабильную сеть.
MODEL_REPO="mlx-community/Qwen3.5-9B-4bit"
MODEL_DIR="$HOME/.lmstudio/models/mlx-community/Qwen3.5-9B-4bit"
MODEL_READY=0

# Всё, что касается встроенной модели, делаем только если она включена.
# При EMBEDDED_MODEL=0 думает LM Studio: ни искать веса на диске, ни тем
# более докачивать 6 ГБ не нужно — запуск от этого заметно быстрее.
if [ "$USE_EMBEDDED" -eq 1 ]; then
    # LM Studio уже мог скачать эквивалентную 4-bit сборку в свою папку.
    # Переиспользуем её, чтобы не занимать ещё 6 ГБ.
    LMSTUDIO_4BIT_DIR="$HOME/.lmstudio/models/lmstudio-community/Qwen3.5-9B-MLX-4bit"
    if RUN -c 'import embedded_model, sys; raise SystemExit(not embedded_model._is_mlx_model_dir(sys.argv[1]))' "$LMSTUDIO_4BIT_DIR" >/dev/null 2>&1; then
        MODEL_DIR="$LMSTUDIO_4BIT_DIR"
    fi
    if RUN -c 'import embedded_model, sys; raise SystemExit(not embedded_model._is_mlx_model_dir(sys.argv[1]))' "$MODEL_DIR" >/dev/null 2>&1; then
        MODEL_READY=1
    fi
else
    echo "✓ Думает LM Studio — встроенная модель не запускается."
fi

if [ "$USE_EMBEDDED" -eq 1 ] && [ "$MODEL_READY" -eq 0 ]; then
    [ -x "$PROJECT_DIR/.venv/bin/hf" ] || fail "Не найдена команда hf."
    echo
    echo "↓ Докачиваю Qwen3.5-9B-4bit — дождитесь 100%."
    echo "  Уже загруженные данные сохраняются между запусками."
    echo
    export HF_HUB_DISABLE_XET=1
    mkdir -p "$MODEL_DIR"
    DOWNLOAD_LOG="$PROJECT_DIR/logs/model-download.log"
    "$PROJECT_DIR/.venv/bin/hf" download "$MODEL_REPO" \
        --local-dir "$MODEL_DIR" --max-workers 2 > "$DOWNLOAD_LOG" 2>&1 &
    DOWNLOAD_PID=$!

    while kill -0 "$DOWNLOAD_PID" 2>/dev/null; do
        PROGRESS=$(RUN model_progress.py "$MODEL_DIR" 2>/dev/null)
        printf "\r  %s" "${PROGRESS:-Скачано: считаю…}"
        sleep 5
    done
    wait "$DOWNLOAD_PID"
    DOWNLOAD_CODE=$?
    DOWNLOAD_PID=""
    echo
    if [ "$DOWNLOAD_CODE" -ne 0 ]; then
        tail -n 20 "$DOWNLOAD_LOG"
        fail "Загрузка модели прервана. Запустите Джарвис ещё раз для продолжения."
    fi
    RUN -c 'import embedded_model, sys; raise SystemExit(not embedded_model._is_mlx_model_dir(sys.argv[1]))' "$MODEL_DIR" \
        || fail "Файлы модели скачаны не полностью."
    echo "✓ Модель полностью установлена."
fi

export PORT=5050
export HOST=127.0.0.1
# Диспетчер дня продолжает напоминать при закрытой вкладке браузера.
# Сервер живёт, пока открыт этот видимый Terminal; остановка — Ctrl+C или ⏻.
export AGENTS_AUTOSTOP=0
# Какой движок думает — решает .env, а не лаунчер.
#   EMBEDDED_MODEL=0 — через LM Studio (одна модель на все программы)
#   EMBEDDED_MODEL=1 — встроенная MLX (работает без LM Studio)
# Раньше здесь стояло жёсткое =1, и оно перекрывало .env: переменные
# окружения сильнее файла настроек, поэтому правка .env не срабатывала.
ENV_EMBEDDED=$(grep -E '^EMBEDDED_MODEL=' .env 2>/dev/null | tail -1 | cut -d= -f2 | tr -d '[:space:]')
export EMBEDDED_MODEL="${ENV_EMBEDDED:-1}"
export EMBEDDED_MODEL_WARMUP=0
export EMBEDDED_MODEL_IDLE_SECONDS=120
export EMBEDDED_MODEL_CACHE_MB=256
export WHISPER_PYTHON="$PROJECT_DIR/.whisper-venv/bin/python3"
export HF_HOME="${HF_HOME:-$HOME/.cache/huggingface}"
if [ "$MODEL_READY" -eq 1 ] || RUN -c 'import embedded_model, sys; raise SystemExit(not embedded_model._is_mlx_model_dir(sys.argv[1]))' "$MODEL_DIR" >/dev/null 2>&1; then
    export EMBEDDED_MODEL_PATH="$MODEL_DIR"
fi

# Голосовой дневник ставится отдельно и в фоне: сервер и чат не ждут тяжёлые
# зависимости Whisper, а пользователь видит процесс в этом Терминале.
WHISPER_LOG="$PROJECT_DIR/logs/whisper-install.log"
WHISPER_PID_FILE="$PROJECT_DIR/logs/whisper-install.pid"
if "$WHISPER_PYTHON" -c 'import faster_whisper' >/dev/null 2>&1; then
    echo "✓ Голосовой дневник готов."
elif [ -f "$WHISPER_PID_FILE" ] && kill -0 "$(cat "$WHISPER_PID_FILE" 2>/dev/null)" 2>/dev/null; then
    echo "↓ Голосовой дневник ещё устанавливается в фоне."
else
    echo "↓ Устанавливаю голосовой дневник отдельно (основной запуск не блокируется)."
    (
        if [ ! -x "$WHISPER_PYTHON" ]; then
            /usr/bin/python3 -m venv "$PROJECT_DIR/.whisper-venv"
        fi
        "$PROJECT_DIR/.whisper-venv/bin/python3" -m pip install --upgrade pip wheel
        "$PROJECT_DIR/.whisper-venv/bin/python3" -m pip install -r requirements_voice.txt
    ) >> "$WHISPER_LOG" 2>&1 &
    echo "$!" > "$WHISPER_PID_FILE"
fi

# Google Calendar — дополнительный компонент. Ошибка сети не блокирует
# основной сервер; при следующем запуске установка продолжится.
if RUN -c 'import googleapiclient.discovery, google_auth_oauthlib.flow, google.auth' >/dev/null 2>&1; then
    echo "✓ Компоненты Google Calendar готовы."
else
    echo "↓ Устанавливаю Google Calendar (один раз)…"
    if RUN -m pip install -r requirements_calendar.txt; then
        echo "✓ Google Calendar готов к подключению."
    else
        echo "⚠ Google Calendar пока не установлен; Джарвис продолжит работу без него."
    fi
fi

SERVER_LOG="$PROJECT_DIR/logs/jarvis-server.log"
compact_log "$SERVER_LOG"
echo
echo "· Запускаю сервер Джарвиса на 5050…"
# exec внутри фоновой функции сохраняет $! именно за Python/arch, а не
# промежуточным bash, после остановки которого сервер мог остаться жить.
launch_server() {
    if [ "$(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ]; then
        exec /usr/bin/arch -arm64 "$PY" scripts/run_local_owner.py
    else
        exec "$PY" scripts/run_local_owner.py
    fi
}
launch_server >> "$SERVER_LOG" 2>&1 &
SERVER_PID=$!

READY=0
for i in $(seq 1 120); do
    if RUN scripts/launcher_lifecycle.py status --project "$PROJECT_DIR" --port 5050 \
            --expected-pid "$SERVER_PID" >/dev/null 2>&1; then
        READY=1
        break
    fi
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
        break
    fi
    if [ $((i % 5)) -eq 0 ]; then
        echo "  жду сервер… ${i} с"
    fi
    sleep 1
done

if [ "$READY" -ne 1 ]; then
    echo
    echo "Последние строки сервера:"
    tail -n 20 "$SERVER_LOG"
    fail "Сервер не ответил на порту 5050."
fi

echo
echo "✅ Джарвис работает: http://127.0.0.1:5050/"
echo "   Быстрая проверка запуска пройдена."
echo "   Полная проверка: «🩺 Состояние» → «Проверить всё»."
echo "   Браузер можно закрыть — напоминания продолжат работать."
echo "   Экономия памяти: модель загружается по вопросу и выгружается через 2 минуты."
echo "   Терминал оставьте открытым. Для выключения нажмите Ctrl+C."
echo

open_jarvis_browser

wait "$SERVER_PID"
SERVER_PID=""
