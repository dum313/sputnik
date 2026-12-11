#!/bin/bash
# Видимый запуск: окружение → сервер 5050 → экран «Сегодня».

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
EXPECTED_PROJECT="${JARVIS_PROJECT_DIR:-$PROJECT_DIR}"
if [ ! -f "$PROJECT_DIR/app.py" ] && [ -f "$EXPECTED_PROJECT/app.py" ]; then
    PROJECT_DIR="$EXPECTED_PROJECT"
fi
cd "$PROJECT_DIR" || exit 1

if [ "$(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ]; then
    NATIVE_ARCH=arm64
else
    NATIVE_ARCH=x86_64
fi

native_python() {
    if [ "$NATIVE_ARCH" = arm64 ]; then
        /usr/bin/arch -arm64 "$@"
    else
        "$@"
    fi
}

check_python() {
    [ -x "$1" ] && native_python "$1" -I -c \
        'import platform, sys; sys.exit(not (sys.version_info >= (3, 11) and platform.machine() == sys.argv[1]))' \
        "$NATIVE_ARCH" >/dev/null 2>&1
}

find_bootstrap_python() {
    local binary candidate
    for binary in python3 python3.14 python3.13 python3.12 python3.11; do
        for candidate in "$(type -P "$binary")" "/opt/homebrew/bin/$binary" "/usr/local/bin/$binary" \
            "/Library/Frameworks/Python.framework/Versions/Current/bin/$binary"; do
            # Штатный python3 может быть заглушкой установки Command Line Tools.
            if [ "$candidate" = /usr/bin/python3 ] && ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
                continue
            fi
            if check_python "$candidate"; then
                printf '%s\n' "$candidate"
                return 0
            fi
        done
    done
    return 1
}

# Сначала завершается локальная транзакция обновления. После этого bash
# перечитывает уже целый выпуск и держит его до остановки сервера.
if [ -f "$PROJECT_DIR/scripts/install_update_agent.py" ] && [[ "${SPUTNIK_START_LEASE:-}" != "$$:"* ]]; then
    BOOTSTRAP="$PROJECT_DIR/.venv/bin/python3"
    if ! check_python "$BOOTSTRAP"; then
        BOOTSTRAP=$(find_bootstrap_python) || { echo "Для запуска нужен Python 3.11+ ($NATIVE_ARCH)."; exit 1; }
    fi
    if [ "$NATIVE_ARCH" = arm64 ]; then
        exec /usr/bin/arch -arm64 "$BOOTSTRAP" -I "$PROJECT_DIR/scripts/install_update_agent.py" launch
    fi
    exec "$BOOTSTRAP" -I "$PROJECT_DIR/scripts/install_update_agent.py" launch
fi
unset SPUTNIK_START_LEASE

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
    # При повторном открытии работающего кабинета сохраняем вкладку и её ввод.
    if [ -d "/Applications/Google Chrome.app" ] || [ -d "$HOME/Applications/Google Chrome.app" ]; then
        if ! /usr/bin/osascript - "$JARVIS_URL" "${1:-reload}" <<'APPLESCRIPT'
on run argv
    set targetURL to item 1 of argv
    set reloadExisting to ((item 2 of argv) is "reload")
    tell application "Google Chrome"
        activate
        set foundTab to false
        repeat with browserWindow in windows
            set tabNumber to 0
            repeat with browserTab in tabs of browserWindow
                set tabNumber to tabNumber + 1
                if (URL of browserTab) starts with targetURL then
                    if reloadExisting then set URL of browserTab to targetURL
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
        if [ -x "$PROJECT_DIR/.venv/bin/python3" ]; then
            "$PROJECT_DIR/.venv/bin/python3" -I "$PROJECT_DIR/scripts/run_local_owner.py" --reuse-only
            case $? in
                0) open_jarvis_browser reuse ;;
                3) echo "· Джарвис запускается. Кабинет откроется, когда сервер будет готов." ;;
                *) fail "Безопасный локальный сервер на порту 5050 не подтверждён." ;;
            esac
        else
            echo "· Готовлю окружение. Кабинет откроется после запуска."
        fi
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

prepare_python_environment() {
    local bootstrap_python
    if [ ! -e "$PROJECT_DIR/.venv" ] && [ ! -L "$PROJECT_DIR/.venv" ]; then
        bootstrap_python=$(find_bootstrap_python) \
            || fail "Не найден Python 3.11+ ($NATIVE_ARCH). Установите его с python.org или через Homebrew и запустите Джарвиса снова."
        echo "· Создаю окружение .venv…"
        native_python "$bootstrap_python" -I -m venv "$PROJECT_DIR/.venv" \
            || fail "Не удалось создать .venv. Проверьте свободное место и права на папку проекта."
    fi
    check_python "$PY" \
        || fail "Окружение .venv не запускается в режиме $NATIVE_ARCH на Python 3.11+. Переместите старую .venv и откройте Джарвиса снова."
    echo "✓ Python и окружение готовы."
}

PY="$PROJECT_DIR/.venv/bin/python3"
RUN() { native_python "$PY" "$@"; }

prepare_python_environment
RUN -I scripts/install_capture_service.py || echo "· Быстрый ввод через меню Службы пока недоступен."

# Переиспользуем сервер этой папки только с подтверждённым локальным профилем.
if RUN -I scripts/run_local_owner.py --reuse-only; then
    echo "✓ Сервер 5050 уже работает."
    open_jarvis_browser reuse
    echo "Можно закрыть это окно."
    exit 0
else
    SERVER_STATUS=$?
    [ "$SERVER_STATUS" -eq 3 ] || fail "Безопасный локальный сервер на порту 5050 не подтверждён."
fi

check_core_modules() {
    RUN -I -c 'import anthropic, apscheduler, dotenv, flask, flask_cors, icalendar, openai, pypdf, recurring_ical_events, requests' >/dev/null 2>&1
}

if ! check_core_modules; then
    echo "· Устанавливаю компоненты кабинета…"
    # Не выводим лог менеджера пакетов: адрес зеркала может содержать ключ.
    if ! RUN -I -m pip --disable-pip-version-check install --no-input \
        --timeout 10 --retries 1 -r requirements_core.txt >/dev/null 2>&1 || ! check_core_modules; then
        fail "Не удалось установить компоненты кабинета. Проверьте сеть или установите requirements_core.txt в .venv из локальных пакетов."
    fi
fi
echo "✓ Компоненты кабинета готовы."

# Модель и дополнительные инструменты настраиваются отдельно от запуска.
# Настройки из окружения или .env читает само приложение.
export AGENTS_AUTOSTOP=0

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
echo "   Модель можно выбрать на экране «Сегодня». Задачи доступны без модели."
echo "   Терминал оставьте открытым. Для выключения нажмите Ctrl+C."
echo

open_jarvis_browser

# Подготовка голосового дневника — отдельно от запуска кабинета.
start_voice_setup() {
    # Пользовательский интерпретатор может быть общим с другими проектами.
    if [ -n "${WHISPER_PYTHON+x}" ] || grep -Eq \
        '^[[:space:]]*(export[[:space:]]+)?WHISPER_PYTHON[[:space:]]*=' .env 2>/dev/null; then
        return 0
    fi
    local voice_python="$PROJECT_DIR/.whisper-venv/bin/python3"
    local voice_log="$PROJECT_DIR/logs/whisper-install.log"
    local pid_file="$PROJECT_DIR/logs/whisper-install.pid"
    if "$voice_python" -I -c 'import faster_whisper' >/dev/null 2>&1; then
        return 0
    fi
    if [ -f "$pid_file" ] && kill -0 "$(cat "$pid_file" 2>/dev/null)" 2>/dev/null; then
        return 0
    fi
    echo "↓ Голосовой дневник подготавливается отдельно. Кабинет уже доступен."
    (
        if [ ! -x "$voice_python" ]; then
            # Системный Python подходит для отдельных зависимостей Whisper,
            # если Command Line Tools уже установлены.
            if [ -x /usr/bin/python3 ] && /usr/bin/xcode-select -p >/dev/null 2>&1; then
                /usr/bin/python3 -I -m venv "$PROJECT_DIR/.whisper-venv" >/dev/null 2>&1 || exit 1
            else
                voice_bootstrap=$(find_bootstrap_python) || exit 1
                native_python "$voice_bootstrap" -I -m venv "$PROJECT_DIR/.whisper-venv" >/dev/null 2>&1 || exit 1
            fi
        fi
        if "$voice_python" -I -m pip --disable-pip-version-check install --no-input \
            --timeout 10 --retries 1 -r requirements_voice.txt >/dev/null 2>&1; then
            echo "Голосовой дневник готов."
        else
            echo "Не удалось установить requirements_voice.txt. Проверьте сеть или установите пакеты в .whisper-venv вручную."
        fi
    ) > "$voice_log" 2>&1 &
    echo "$!" > "$pid_file"
}
start_voice_setup

wait "$SERVER_PID"
SERVER_PID=""
