import hashlib
import os
import tempfile

from pathlib import Path

import httpx

from backend.plugin.ai_buddy.utils.knowledge_rerank import RERANK_DIR

_REPOSITORY = 'https://huggingface.co/Xenova/bge-reranker-base/resolve/280bcc27a84e0b898c251e06fddb25171bd9b101'
_FILES = {
    'tokenizer.json': '48564c5c7d3fa64d85d95e65414a542385f88b0f128fd8d4163fd7a57f2be05c',
    'onnx/model_quantized.onnx': 'dd98f3e67837d23210a6b7550c08cced4f61845b940ac45be3565840a10f3244',
}


def install() -> None:
    """按固定版本和文件摘要安装本地重排模型"""
    RERANK_DIR.mkdir(parents=True, exist_ok=True)
    for name, digest in _FILES.items():
        target = RERANK_DIR / Path(name).name
        if target.is_file():
            with target.open('rb') as existing:
                if hashlib.file_digest(existing, 'sha256').hexdigest() == digest:
                    continue
        with tempfile.NamedTemporaryFile(dir=RERANK_DIR, delete=False) as output:
            temp = Path(output.name)
            try:
                checksum = hashlib.sha256()
                with httpx.stream('GET', f'{_REPOSITORY}/{name}', follow_redirects=True, timeout=120) as response:
                    response.raise_for_status()
                    for data in response.iter_bytes():
                        output.write(data)
                        checksum.update(data)
                if checksum.hexdigest() != digest:
                    raise ValueError(f'{name} 校验失败')
                output.close()
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)


if __name__ == '__main__':
    install()
