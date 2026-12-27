"""Prosodic boundaries of Chinese text, by PaddleSpeech's prosody predictor (ERNIE 1.0, trained on CSMSC and
AISHELL-3; examples/other/rhy, model rhy_frontend.zip from paddlespeech.cdn.bcebos.com). Run with the separate
venv ~/tools/rhy-venv (paddlepaddle 2.6 + paddlenlp 2.6), the app's venv has no Paddle:

    ~/tools/rhy-venv/bin/python scripts/rhy_predict.py < texts.jsonl > levels.jsonl

Each input line is a JSON string; each output line is {"chars": "...", "levels": [...]}: for every kept character
(Chinese, letters, digits) the boundary after it, 0 none, 1 prosodic word (#1), 2 prosodic phrase (#2),
3 intonational phrase (#3), 4 sentence end (#4). Follows paddlespeech/t2s/frontend/rhy_prediction/rhy_predictor.py.
"""
import json
import os
import re
import sys

import paddle
import paddle.nn as nn
from paddlenlp.transformers import ErnieForTokenClassification, ErnieTokenizer

MODEL = os.path.expanduser(os.environ.get("RHY_MODEL", "~/models/rhy/rhy_frontend"))


class ErnieLinear(nn.Layer):  # paddlespeech/text/models/ernie_linear, the part used for prediction
    def __init__(self, num_classes: int, pretrained_token: str):
        super().__init__()
        self.ernie = ErnieForTokenClassification.from_pretrained(pretrained_token, num_labels=num_classes)

    def forward(self, input_ids, token_type_ids=None):
        return self.ernie(input_ids, token_type_ids=token_type_ids)


def main() -> None:
    paddle.set_device("cpu")
    model = ErnieLinear(5, "ernie-1.0")
    model.set_state_dict(paddle.load(os.path.join(MODEL, "snapshot_iter_2600_main_params.pdz")))
    model.eval()
    tokenizer = ErnieTokenizer.from_pretrained("ernie-1.0")
    for line in sys.stdin:
        if not line.strip():
            continue
        text = re.sub(r"[^A-Za-z0-9一-龥]", "", json.loads(line).lower())
        levels = []
        for k in range(0, len(text), 500):  # the model takes 512 tokens
            part = text[k:k + 500]
            tokens = tokenizer(list(part), return_length=True, is_split_into_words=True)
            with paddle.no_grad():
                logits = model(paddle.to_tensor(tokens["input_ids"]).unsqueeze(0), paddle.to_tensor(tokens["token_type_ids"]).unsqueeze(0))
            levels += paddle.argmax(logits, axis=-1).squeeze(0).tolist()[1:tokens["seq_len"] - 1]
        print(json.dumps({"chars": text, "levels": levels}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
