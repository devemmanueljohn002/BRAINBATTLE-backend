from fastapi import APIRouter
from app.api.v1.endpoints import auth, admin, student, teacher, competitions, speed_challenges, platform

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(admin.router)
api_router.include_router(student.router)
api_router.include_router(teacher.router)
api_router.include_router(competitions.router)
api_router.include_router(speed_challenges.router)
api_router.include_router(platform.router)
