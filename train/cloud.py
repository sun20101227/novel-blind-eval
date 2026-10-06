"""Shared training artifact lifecycle; imported before loading expensive GPU models."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from novel_blind_eval.drive_backup import ArtifactStore, DriveError


def prepare(output):
    path = Path(output)
    if path.exists() and any(path.iterdir()):
        raise DriveError("训练输出目录不是空的。请用新的 --out 目录；之前未上传完的成果用 python -m novel_blind_eval.drive_backup <旧目录> 继续上传")
    store = ArtifactStore(output)
    store.client.check_folder()
    print("Google Drive 已连接：检查点与最终成果会自动上传，校验后清理本地文件。")
    return store


def callback(store):
    # Import after unsloth, which patches transformers during initialization.
    from transformers import TrainerCallback

    class UploadCheckpoint(TrainerCallback):
        def on_save(self, args, state, control, **kwargs):
            if state.is_world_process_zero:
                store.publish(Path(args.output_dir) / f"checkpoint-{state.global_step}")
            return control

    return UploadCheckpoint()
