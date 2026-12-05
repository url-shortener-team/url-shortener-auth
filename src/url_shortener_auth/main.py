from importlib.metadata import version

from fastapi import FastAPI

app = FastAPI(
    title="URL Shortener Auth Service",
    version=version("url-shortener-auth"),
)
