from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from app.core.config import settings
from app.api.routes import auth , notifications, templates

app = FastAPI(
    title=settings.APP_NAME,
    description="A scalable multi-channel notification service supporting Email, SMS and Push",
    version="1.0.0",
    debug=settings.DEBUG
)

app.include_router(auth.router)
app.include_router(notifications.router)
app.include_router(templates.router)


@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "app": settings.APP_NAME
    }

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title=settings.APP_NAME,
        version="1.0.0",
        routes=app.routes,
    )
    openapi_schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }
    }
    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi

