"""Пример API-теста для UCP."""

import allure
import requests


@allure.title("Пример GET-запроса к httpbin")
def test_sample_get_httpbin():
    response = requests.get("https://httpbin.org/get", timeout=15)
    assert response.status_code == 200