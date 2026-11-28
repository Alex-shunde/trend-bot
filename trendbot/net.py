# -*- coding: utf-8 -*-
"""HTTP 基础设施：统一 UA、重试、限速、异常类型。

设计前提：GitHub Actions 的出口 IP 是微软 Azure 机房段，TikTok / Etsy
这类站点会优先拦截。所以这里的策略是「慢、像人、三次就放弃」——
失败要第一时间暴露在报告里，而不是死磕到被封。
"""

import os
import random
import time

import requests

UA_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
]
# 注意：实测 macOS 的 UA 在 shop.tiktok.com 会拿到 5KB 的空壳页（HTTP 200 但没数据），
# 所以这里只用 Windows 的 UA。换 UA 前先在目标站上验一遍再进来。

BASE_HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
    # 故意不写 accept-encoding：让它交给 requests 按实际装了的解码器声明。
    # 手写 "gzip, deflate, br" 会让服务端回 brotli，而没装 brotli 就解不出内容，
    # 结果是拿到了 200 和一堆乱码——这种失败最难查。
    "cache-control": "no-cache",
    "pragma": "no-cache",
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "none",
    "upgrade-insecure-requests": "1",
}


class SourceError(RuntimeError):
    """某个数据源整体不可用时抛出，由上层记录到运行日志，不中断整个任务。"""


def make_session():
    s = requests.Session()
    s.headers.update(BASE_HEADERS)
    s.headers["user-agent"] = random.choice(UA_POOL)
    # 默认不信系统代理：本机常见的 http_proxy=127.0.0.1:xxxx 会把境外站
    # 直接变成 502，而且报错信息藏得很深。GitHub Actions 没有代理变量，
    # 关掉也没有副作用。确实要走代理时设 TREND_USE_PROXY=1。
    s.trust_env = os.environ.get("TREND_USE_PROXY", "0") == "1"
    return s


def polite_sleep(low=1.2, high=2.8):
    """每次请求之间随机停顿，避免触发频率限制。"""
    time.sleep(random.uniform(low, high))


def rotate_ua(session):
    """换一个 UA。站点按 UA 返回不同版本页面时，重试用这个才能真的换条路。"""
    session.headers["user-agent"] = random.choice(UA_POOL)


def get(session, url, retries=3, timeout=25, **kwargs):
    """带退避的 GET。4xx（除 403/429）视为不可恢复，立即失败。"""
    last = "未知错误"
    for attempt in range(retries):
        try:
            try:
                resp = session.get(url, timeout=timeout, **kwargs)
            except requests.exceptions.ProxyError:
                # 代理挂了但直连可能通，切一次再试
                session.trust_env = False
                resp = session.get(url, timeout=timeout, **kwargs)
            if resp.status_code == 200:
                return resp
            last = f"HTTP {resp.status_code}"
            if resp.status_code in (403, 429):
                # 被反爬拦了，退避久一点再试
                time.sleep(3.0 * (attempt + 1))
            elif 400 <= resp.status_code < 500:
                break
        except requests.RequestException as exc:
            last = f"{type(exc).__name__}: {exc}"
            time.sleep(1.5 * (attempt + 1))
    raise SourceError(f"{url} 获取失败（{last}）")
