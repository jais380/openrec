import httpx
import os
import time, random
from pathlib import Path
from dotenv import set_key
import sys
from tqdm import tqdm
import getpass

timeout = httpx.Timeout(connect=5, read=30, write=10, pool=5)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}

def create_or_update_env(key: str, secret: str) -> None:
    env_path = Path.cwd() / ".env"
    env_path.touch(exist_ok=True)
    set_key(env_path, "OPENREC_API_KEY", key)
    set_key(env_path, "OPENREC_API_SECRET", secret)
    os.environ["OPENREC_API_KEY"] = key
    os.environ["OPENREC_API_SECRET"] = secret

def get_client(base_url: str) -> httpx.Client:
    if base_url.endswith("/"):
        url = base_url[:-1]
    else:
        url = base_url

    fetched_token = get_token(url)

    return httpx.Client(
        base_url=base_url,
        headers= { "Authorization": f"Bearer {fetched_token}" },
        timeout=timeout
    )

def get_token(base_url: str) -> str:
    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        api_key = os.environ.get("OPENREC_API_KEY")
        api_secret = os.environ.get("OPENREC_API_SECRET")
        if api_key is None or api_secret is None:
            data = register_user(client)
            api_key, api_secret = data["apiKey"], data["apiSecret"]
            create_or_update_env(api_key, api_secret)
        return generate_token(client, api_key, api_secret)["token"]

def register_user(client: httpx.Client) -> dict:
    username = input("username: ")
    email = input("email: ")
    password = getpass.getpass("password: ")
    confirm_password = getpass.getpass("confirm password: ")

    resp = client.post("/api/auth/register", data={
        "username": username,
        "email": email,
        "password": password,
        "confirmPassword": confirm_password
    })

    resp.raise_for_status()
    result = resp.json()

    return result["data"]

def prompt_login() -> tuple[str, str]:
    email = input("email: ")
    password = getpass.getpass("password: ")
    return email, password

def login(base_url: str, email: str, password: str) -> httpx.Client:
    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        resp = client.post("/api/auth/login", data={"email": email, "password": password})
        resp.raise_for_status()
        token = resp.json()["data"]["token"]
    return httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout)

def request_regeneration(client: httpx.Client) -> tuple[str, str, str]:
    resp = client.post("/api/auth/keys/regenerate")
    resp.raise_for_status()
    result = resp.json()
    data = result["data"]
    return data["apiKey"], data["apiSecret"], result["message"]

def regenerate(client: httpx.Client) -> str:
    api_key, api_secret, message = request_regeneration(client)
    create_or_update_env(api_key, api_secret)
    return message

def describe_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        body = " ".join(exc.response.text.split())[:300]
        text = f"{exc.response.status_code} {exc.response.reason_phrase} from {exc.request.url.path}"
        return f"{text}: {body}" if body else text
    return str(exc)

def generate_token(client: httpx.Client, api_key: str, api_secret: str) -> dict:
    resp = client.post("/api/auth/token", headers={
        "x-api-key": api_key,
        "x-api-secret": api_secret,
    })

    resp.raise_for_status()
    result = resp.json()
    return result["data"]

def countdown_sleep(delay: float) -> None:
    end = time.monotonic() + delay
    with tqdm(total=delay, desc="retrying", leave=False, file=sys.stderr, disable=None,
              bar_format="{desc} {bar} {n:.1f}/{total:.1f}s") as bar:
        while (left := end - time.monotonic()) > 0:
            step = min(0.1, left)
            time.sleep(step)
            bar.update(step)

def request_with_retry(client: httpx.Client, method: str, url: str,
                       *, max_attempts: int = 5, base_delay: float = 1.0, max_delay: float = 30.0,
                       sleep = countdown_sleep, **kwargs) -> httpx.Response:

    last_exc = None
    refreshed = False
    for attempt in range(1, max_attempts + 1):
        retry_after = None
        try:
            resp = client.request(method, url, **kwargs)

        except httpx.TransportError as exc:
            last_exc = exc
            tqdm.write(f"attempt {attempt}/{max_attempts} failed: {exc!r}", file=sys.stderr)

        else:
            if resp.status_code not in RETRYABLE_STATUS:
                if resp.is_success:
                    return resp

                elif resp.status_code == 401 and not refreshed:
                    tqdm.write("token expired, refreshing...", file=sys.stderr)
                    newClient = get_client(str(client.base_url))
                    client.headers["Authorization"] = newClient.headers["Authorization"]
                    newClient.close()
                    refreshed = True

                    last_exc = httpx.HTTPStatusError(f"Http {resp.status_code}", request = resp.request, response = resp)
                    continue

                elif resp.status_code == 401:
                    resp.raise_for_status()

                else:
                    resp.raise_for_status()

            last_exc = httpx.HTTPStatusError(f"Http {resp.status_code}", request = resp.request, response = resp)
            retry_after: str | None = resp.headers.get("Retry-After")

        if attempt == max_attempts:
            raise last_exc

        delay = min(max_delay, base_delay * 2 ** (attempt - 1))
        delay = random.uniform(0, delay)
        if retry_after and retry_after.isdigit():
            delay = max(delay, float(retry_after))
        sleep(delay)
    raise last_exc
