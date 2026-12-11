"""
backend/main.py  — FastAPI entry point for new_weather_app
"""
import logging
import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from api.routes import router
from api.auth_routes import router as auth_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)

app = FastAPI(title="Weather Analysis API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")
app.include_router(auth_router, prefix="/api")


@app.on_event("startup")
def _warm_login_settings():
    # Read the Weather Settings tab in the background so the first visitor's login
    # page doesn't wait on Google.
    from utils.guest_config import refresh_settings_async
    refresh_settings_async()


@app.get("/health")
def health():
    return {"status": "ok"}


# Serve built React frontend — must come AFTER API routes
_dist = os.path.join(os.path.dirname(__file__), "..", "frontend", "dist")
if os.path.exists(_dist):
    app.mount("/", StaticFiles(directory=_dist, html=True), name="static")
