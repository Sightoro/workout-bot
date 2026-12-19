from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str | None] = mapped_column(String(128))
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Europe/Moscow")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    workouts: Mapped[list[Workout]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    canonical_exercises: Mapped[list[CanonicalExercise]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )


class CanonicalExercise(Base):
    """Каноническое упражнение пользователя (одна строка в динамике)."""

    __tablename__ = "canonical_exercises"
    __table_args__ = (
        UniqueConstraint("user_id", "name_key", name="uq_canonical_exercises_user_name_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    name_key: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped[User] = relationship(back_populates="canonical_exercises")
    aliases: Mapped[list[ExerciseAlias]] = relationship(
        back_populates="canonical_exercise",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ExerciseAlias.id",
    )
    exercises: Mapped[list[Exercise]] = relationship(back_populates="canonical_exercise")


class ExerciseAlias(Base):
    """Вариант названия упражнения, который пользователь уже использовал."""

    __tablename__ = "exercise_aliases"
    __table_args__ = (
        UniqueConstraint("user_id", "alias_key", name="uq_exercise_aliases_user_alias_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    canonical_exercise_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("canonical_exercises.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    alias: Mapped[str] = mapped_column(String(255), nullable=False)
    alias_key: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    canonical_exercise: Mapped[CanonicalExercise] = relationship(back_populates="aliases")


class Workout(Base):
    __tablename__ = "workouts"
    __table_args__ = (
        Index("ix_workouts_source_message", "source_chat_id", "source_message_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    performed_on: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="text")
    # Вид тренировки: gym / volleyball / bodyweight.
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="gym", server_default="gym"
    )
    # Короткая заметка для отметок («2 часа», «спина») или пояснение.
    note: Mapped[str | None] = mapped_column(String(500))
    # Откуда пришло сообщение — для защиты от дублей при повторной доставке
    # Telegram и для редактирования тренировки при исправлении сообщения.
    source_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    source_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped[User] = relationship(back_populates="workouts")
    exercises: Mapped[list[Exercise]] = relationship(
        back_populates="workout",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Exercise.position",
    )


class Exercise(Base):
    __tablename__ = "exercises"
    __table_args__ = (
        UniqueConstraint("workout_id", "name_key", name="uq_exercises_workout_name_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    workout_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("workouts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    name_key: Mapped[str] = mapped_column(String(200), nullable=False)
    # Исходное название, как его распознал парсер (до канонизации).
    original_name: Mapped[str | None] = mapped_column(String(200))
    canonical_exercise_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "canonical_exercises.id",
            ondelete="SET NULL",
            name="fk_exercises_canonical_exercise",
        ),
        nullable=True,
        index=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    workout: Mapped[Workout] = relationship(back_populates="exercises")
    canonical_exercise: Mapped[CanonicalExercise | None] = relationship(back_populates="exercises")
    set_groups: Mapped[list[SetGroup]] = relationship(
        back_populates="exercise",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="SetGroup.position",
    )


class SetGroup(Base):
    """Блок подходов с одним весом и одинаковым количеством повторений."""

    __tablename__ = "set_groups"
    __table_args__ = (
        # 0 кг — упражнение с собственным весом (подтягивания, отжимания и т.п.).
        CheckConstraint("weight_kg >= 0", name="ck_set_groups_weight_nonnegative"),
        CheckConstraint("sets >= 1 AND sets <= 100", name="ck_set_groups_sets_range"),
        CheckConstraint("reps >= 1 AND reps <= 1000", name="ck_set_groups_reps_range"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    exercise_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exercises.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    weight_kg: Mapped[Decimal] = mapped_column(Numeric(7, 2), nullable=False)
    sets: Mapped[int] = mapped_column(Integer, nullable=False)
    reps: Mapped[int] = mapped_column(Integer, nullable=False)

    exercise: Mapped[Exercise] = relationship(back_populates="set_groups")

    @property
    def volume_kg(self) -> Decimal:
        return self.weight_kg * self.sets * self.reps
