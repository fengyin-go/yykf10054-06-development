"""故障分类模型"""
from __future__ import annotations

import hashlib
from typing import Any

FAULT_KW = {"轴承故障":["振动异常","温度骤升","异响","磨损","游隙"],"润滑不良":["粘度下降","铁谱异常","油温过高","泡沫"],"电气故障":["短路","过载","绝缘","跳闸","电弧"],"密封失效":["泄漏","压力下降","密封圈","裂纹"]}

# 本地关键词分类器的版本标识；复查文件要凭它锁定“当时使用的模型版本”。
MODEL_VERSION = "rule-keyword-v1"


def classify(text:str)->dict[str,Any]:
    tl=text.lower();scores:dict[str,int]={}
    for cat,words in FAULT_KW.items():
        s=sum(1 for w in words if w.lower() in tl)
        if s>0:scores[cat]=s
    if not scores:return{"category":"未知","confidence":0.0}
    t=sum(scores.values());b=max(scores,key=scores.get)
    return{"category":b,"confidence":round(scores[b]/t,3)}


def should_review(c:float,t:float=0.6)->bool:return c<t


def model_fingerprint() -> str:
    """关键词表与版本号的指纹，用于复查文件校验模型本身没有被调换。"""
    payload = f"{MODEL_VERSION}|{FAULT_KW!r}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
