"""Structured status messages for the local web server, with no transcript logging."""
import json
import sys


def emit(**data):
    print(json.dumps(data), flush=True)


def main():
    try:
        from .process_remaining import process_video
        source, desired, language, profile, mode = sys.argv[1:]
        result = process_video(
            source, desired, language=language or None, enhanced=profile == "enhanced",
            mode=mode, report=lambda message: emit(message=message),
        )
        emit(result=result)
        return 0
    except ImportError as exc:
        emit(error=f"组件加载失败（{exc.name}），请重新运行 DEPLOY.cmd。")
    except PermissionError:
        emit(error="保存文件夹无法写入，请选择其他文件夹。")
    except MemoryError:
        emit(error="内存不足，请先关闭其他占用内存的程序。")
    except RuntimeError as exc:
        emit(error=str(exc).splitlines()[0][:220])
    except Exception as exc:
        emit(error=f"处理异常（{type(exc).__name__}），请检查视频和保存位置。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
