import os

import requests
from bs4 import BeautifulSoup

def get_google_index_count(domain):
    query = f"site:{domain}"
    google_url = f"https://www.google.com/search?q={query}"
    headers = {"User-Agent": "Mozilla/5.0"}

    response = requests.get(google_url, headers=headers)
    soup = BeautifulSoup(response.text, "html.parser")

    result_stats = soup.find("div", {"id": "result-stats"})
    if result_stats:
        return result_stats.text
    return "未找到结果"


domains = [d.strip() for d in os.environ.get("INDEX_DOMAINS", "").split(",") if d.strip()]
if not domains:
    raise SystemExit("请通过环境变量 INDEX_DOMAINS 指定要查询的域名，多个域名用逗号分隔")
for domain in domains:
    print(f"{domain} 收录数量: {get_google_index_count(domain)}")
