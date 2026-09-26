# -*- coding: utf-8 -*-
"""
Main entry point for multi-agent CLI.

Usage:
    python main.py                    (use default task)
    python main.py "Your custom task" (use custom task)
    python main.py --skills           (list available skills)
"""

import sys
import config
import logger as log_module
import agents
import memory
import skills as skills_module


def main(task: str = None) -> int:
    """
    Run multi-agent workflow from CLI.
    
    Args:
        task: Task description (or None to use default)
    
    Returns:
        Exit code (0 = success, 1 = error)
    """
    # Validate configuration at startup
    validation_errors = config.validate_startup()
    if validation_errors:
        print("❌ Configuration errors:\n")
        for error in validation_errors:
            print(f"  • {error}")
        print()
        return 1
    
    # Use provided task or default
    if task is None:
        task = (
            "Клиент ищет 2-комнатную квартиру в новостройке до 12 млн руб, "
            "рядом со школой и метро. Подготовь подборку и краткое письмо."
        )
    
    log_module.log_info("=" * 60)
    log_module.log_info("Starting agent orchestration")
    log_module.log_info(f"MODE={config.MODE}")
    
    try:
        # Run orchestration
        result = agents.orchestrate_command(task)
        
        # Check if any agents succeeded
        successful_steps = [s for s in result.get("steps", []) if s.get("status") == "success"]
        
        if successful_steps:
            print(f"✓ Workflow complete: {len(successful_steps)} agents succeeded")
            print(f"  Shared memory saved to: {config.PAMYAT_FILE}\n")
            
            # Show memory stats
            stats = memory.get_memory_stats()
            log_module.log_info(f"Memory stats: {stats}")
            
            return 0
        else:
            print("❌ No agents could complete the task. Check configuration and try again.\n")
            log_module.log_error("All agents failed")
            return 1
    
    except Exception as e:
        error_msg = f"Orchestration failed: {e}"
        print(f"❌ {error_msg}\n")
        log_module.log_error(error_msg, exc_info=True)
        return 1


if __name__ == "__main__":
    # Список навыков: python main.py --skills
    if len(sys.argv) > 1 and sys.argv[1] == "--skills":
        all_skills = skills_module.load_skills()
        if not all_skills:
            print(f"Навыков нет. Добавь .md файлы в: {config.SKILLS_DIR}")
        else:
            print(f"Навыки ({config.SKILLS_DIR}):\n")
            for s in all_skills:
                sched = f" · ⏰ {s['schedule_raw']}" if s["schedule_raw"] else ""
                print(f"  • {s['name']} — триггеры: {', '.join(s['triggers']) or '—'}{sched}")
        sys.exit(0)

    # Get task from command line or use default
    task = sys.argv[1] if len(sys.argv) > 1 else None

    exit_code = main(task)
    sys.exit(exit_code)
