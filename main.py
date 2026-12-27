
import os
import json
import urllib.request
import urllib.error

key = os.environ.get("GEMINI_API_KEY", "").strip()

if not key:
    raise SystemExit("GEMINI_API_KEY не найден")

url = "https://generativelanguage.googleapis.com/v1beta/models"

request = urllib.request.Request(
    url,
    headers={"x-goog-api-key": key},
    method="GET"
)

try:
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read())
        print("УСПЕХ! HTTP:", response.status)
        print("Google принял ключ.")
        print("Количество моделей:", len(data.get("models", [])))

except urllib.error.HTTPError as e:
    print("HTTP ОШИБКА:", e.code)
    print(e.read().decode("utf-8"))

except Exception as e:
    print("ОШИБКА СОЕДИНЕНИЯ:", repr(e))
