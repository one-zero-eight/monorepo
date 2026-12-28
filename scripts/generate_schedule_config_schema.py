from pathlib import Path

from src.schedule_assistant.modules.schedule_config.schemas import ScheduleConfig

if __name__ == "__main__":
    ScheduleConfig.save_schema(
        Path(__file__).resolve().parents[1] / "src/schedule_assistant/schedule-config.schema.yaml"
    )
