from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field


class UserOut(BaseModel):
    telegram_user_id: int
    username: str | None = None
    first_name: str | None = None


class SetGroupOut(BaseModel):
    weight_kg: float
    sets: int
    reps: int
    volume_kg: float


class ExerciseOut(BaseModel):
    id: int
    name: str
    original_name: str | None = None
    canonical_exercise_id: int | None = None
    groups: list[SetGroupOut]
    total_sets: int
    total_reps: int
    total_volume_kg: float
    max_weight_kg: float


class WorkoutOut(BaseModel):
    id: int
    performed_on: date
    source: str
    raw_text: str
    created_at: datetime
    exercises: list[ExerciseOut]
    total_sets: int
    total_volume_kg: float


class WorkoutListOut(BaseModel):
    items: list[WorkoutOut]
    total: int
    limit: int
    offset: int
    user: UserOut | None = None


class CalendarDayOut(BaseModel):
    date: date
    workouts: int
    volume_kg: float


class CalendarOut(BaseModel):
    year: int
    month: int = Field(ge=1, le=12)
    days: list[CalendarDayOut]
    total_workouts: int
    total_volume_kg: float
    user: UserOut | None = None


class HealthOut(BaseModel):
    status: str
    database: str
