"""FastAPI dependency providers."""

from fastapi import Request

from app.services.chat import ChatCompletionService


def get_chat_service(request: Request) -> ChatCompletionService:
    return request.app.state.chat_service
