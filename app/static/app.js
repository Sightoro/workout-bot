(() => {
  "use strict";

  const MONTHS_NOM = [
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
  ];
  const MONTHS_GEN = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
  ];
  const MONTHS_SHORT = [
    "янв", "фев", "мар", "апр", "май", "июн",
    "июл", "авг", "сен", "окт", "ноя", "дек",
  ];
  // Неделя начинается с понедельника.
  const WEEKDAYS_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"];
  const WEEKDAYS_FULL = [
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
  ];
  const PAGE_LIMIT = 20;

  // Виды тренировок (заглушка фронтенда): цвет квадратика в календаре и символ.
  const KIND_META = {
    gym: { label: "Зал", symbol: "🏋️", color: "#c9f158", order: 0 },
    volleyball: { label: "Волейбол", symbol: "🏐", color: "#ffb26b", order: 1 },
    bodyweight: { label: "Свой вес", symbol: "🤸", color: "#8fd3ff", order: 2 },
  };
  const KIND_FALLBACK = KIND_META.gym;

  function kindMeta(kind) {
    return KIND_META[kind] || KIND_FALLBACK;
  }

  function dayKindList(dayInfo) {
    const kinds = dayInfo && dayInfo.kinds && typeof dayInfo.kinds === "object"
      ? Object.keys(dayInfo.kinds)
      : [];
    return kinds
      .filter((kind) => KIND_META[kind])
      .sort((a, b) => KIND_META[a].order - KIND_META[b].order);
  }

  function dayBackground(kinds) {
    if (kinds.length === 0) return KIND_FALLBACK.color;
    if (kinds.length === 1) return KIND_META[kinds[0]].color;
    const step = 100 / kinds.length;
    const stops = kinds.map((kind, index) => {
      const from = (index * step).toFixed(2);
      const to = ((index + 1) * step).toFixed(2);
      return `${KIND_META[kind].color} ${from}% ${to}%`;
    });
    return `linear-gradient(135deg, ${stops.join(", ")})`;
  }

  const numberFormat0 = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
  const numberFormat1 = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });
  const weightFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

  const now = new Date();
  const TODAY = {
    year: now.getFullYear(),
    month: now.getMonth() + 1,
    day: now.getDate(),
  };

  const urlParams = new URLSearchParams(window.location.search);
  const userParam = (urlParams.get("user") || urlParams.get("telegram_user_id") || "").trim();

  const state = {
    viewYear: TODAY.year,
    viewMonth: TODAY.month,
    selectedDate: null,
    initialLoading: true,
    loadingCalendar: false,
    loadingWorkouts: false,
    loadingMore: false,
    refreshing: false,
    calendar: null,
    daysByDate: new Map(),
    workouts: [],
    total: 0,
    user: null,
    tableError: null,
  };

  const els = {
    layout: document.getElementById("layout"),
    globalError: document.getElementById("globalError"),
    globalErrorTitle: document.getElementById("globalErrorTitle"),
    globalErrorText: document.getElementById("globalErrorText"),
    globalRetryBtn: document.getElementById("globalRetryBtn"),
    statsPeriod: document.getElementById("statsPeriod"),
    statWorkouts: document.getElementById("statWorkouts"),
    statVolume: document.getElementById("statVolume"),
    statDays: document.getElementById("statDays"),
    calendarTitle: document.getElementById("calendarTitle"),
    calendarSummary: document.getElementById("calendarSummary"),
    calendarPrevBtn: document.getElementById("calendarPrevBtn"),
    calendarNextBtn: document.getElementById("calendarNextBtn"),
    calendarTodayBtn: document.getElementById("calendarTodayBtn"),
    calendarGrid: document.getElementById("calendarGrid"),
    clearFilterBtn: document.getElementById("clearFilterBtn"),
    filterChipLabel: document.getElementById("filterChipLabel"),
    refreshBtn: document.getElementById("refreshBtn"),
    tableMeta: document.getElementById("tableMeta"),
    tableError: document.getElementById("tableError"),
    tableErrorText: document.getElementById("tableErrorText"),
    tableRetryBtn: document.getElementById("tableRetryBtn"),
    tableWrap: document.getElementById("tableWrap"),
    workoutsBody: document.getElementById("workoutsBody"),
    emptyState: document.getElementById("emptyState"),
    emptyTitle: document.getElementById("emptyTitle"),
    emptyText: document.getElementById("emptyText"),
    emptyExample: document.getElementById("emptyExample"),
    emptyActionBtn: document.getElementById("emptyActionBtn"),
    tableFooter: document.getElementById("tableFooter"),
    loadMoreBtn: document.getElementById("loadMoreBtn"),
    toast: document.getElementById("toast"),
  };

  // -------------------------------------------------------------------------
  // Утилиты
  // -------------------------------------------------------------------------

  function pad2(value) {
    return String(value).padStart(2, "0");
  }

  function isoDate(year, month, day) {
    return `${year}-${pad2(month)}-${pad2(day)}`;
  }

  const TODAY_ISO = isoDate(TODAY.year, TODAY.month, TODAY.day);

  function addMonths(year, month, delta) {
    let nextMonth = month + delta;
    let nextYear = year;
    while (nextMonth < 1) {
      nextMonth += 12;
      nextYear -= 1;
    }
    while (nextMonth > 12) {
      nextMonth -= 12;
      nextYear += 1;
    }
    return { year: nextYear, month: nextMonth };
  }

  function weekdayIndexMondayFirst(utcDay) {
    return (utcDay + 6) % 7;
  }

  function pluralRu(number, one, few, many) {
    const n = Math.abs(Number(number)) % 100;
    const last = n % 10;
    if (n > 10 && n < 20) return many;
    if (last === 1) return one;
    if (last >= 2 && last <= 4) return few;
    return many;
  }

  function formatInt(value) {
    return numberFormat0.format(Math.round(Number(value) || 0));
  }

  function formatVolume(kg) {
    return `${formatInt(kg)} кг`;
  }

  function formatVolumeCompact(kg) {
    const value = Number(kg) || 0;
    if (value >= 100000) {
      return `${numberFormat1.format(value / 1000)} т`;
    }
    return `${formatInt(value)} кг`;
  }

  function formatWeight(kg) {
    return weightFormat.format(Number(kg) || 0);
  }

  function formatDayMonthGen(iso) {
    const [year, month, day] = iso.split("-").map(Number);
    return `${day} ${MONTHS_GEN[month - 1]}`;
  }

  function formatFullDate(iso) {
    const [year, month, day] = iso.split("-").map(Number);
    const date = new Date(Date.UTC(year, month - 1, day));
    const weekday = WEEKDAYS_FULL[weekdayIndexMondayFirst(date.getUTCDay())];
    return `${day} ${MONTHS_GEN[month - 1]} ${year}, ${weekday}`;
  }

  function dateBadgeParts(iso) {
    const [year, month, day] = iso.split("-").map(Number);
    const date = new Date(Date.UTC(year, month - 1, day));
    return {
      day,
      month: MONTHS_SHORT[month - 1],
      weekday: WEEKDAYS_SHORT[weekdayIndexMondayFirst(date.getUTCDay())],
    };
  }

  function trainingWord(count) {
    return pluralRu(count, "тренировка", "тренировки", "тренировок");
  }

  // -------------------------------------------------------------------------
  // API
  // -------------------------------------------------------------------------

  class ApiError extends Error {
    constructor(status, message) {
      super(message);
      this.name = "ApiError";
      this.status = status;
    }
  }

  async function apiGet(path, params = {}) {
    const query = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== "") {
        query.set(key, String(value));
      }
    });
    if (userParam) {
      query.set("telegram_user_id", userParam);
    }
    const queryString = query.toString();
    const url = `${path}${queryString ? `?${queryString}` : ""}`;

    let response;
    try {
      response = await fetch(url, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
    } catch (error) {
      throw new ApiError(0, "Нет связи с сервером");
    }

    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      payload = null;
    }

    if (!response.ok) {
      let detail = payload && typeof payload.detail === "string" ? payload.detail : "";
      if (payload && Array.isArray(payload.detail)) {
        detail = payload.detail
          .map((item) => (item && typeof item.msg === "string" ? item.msg : ""))
          .filter(Boolean)
          .join("; ");
      }
      throw new ApiError(response.status, detail || `Ошибка сервера (${response.status})`);
    }
    return payload;
  }

  // -------------------------------------------------------------------------
  // Отрисовка: заголовки и статистика
  // -------------------------------------------------------------------------

  function applyCalendar(calendar) {
    state.calendar = calendar;
    state.daysByDate = new Map((calendar.days || []).map((day) => [day.date, day]));
    if (calendar.user) {
      state.user = calendar.user;
    }
  }

  function renderPeriodLabels() {
    const monthName = MONTHS_NOM[state.viewMonth - 1];
    els.calendarTitle.textContent = `${monthName} ${state.viewYear}`;
    els.statsPeriod.textContent = `за ${monthName.toLowerCase()} ${state.viewYear}`;

    if (state.selectedDate) {
      els.filterChipLabel.textContent = formatDayMonthGen(state.selectedDate);
      els.clearFilterBtn.hidden = false;
    } else {
      els.clearFilterBtn.hidden = true;
    }
  }

  function renderStats() {
    const loading = state.initialLoading || state.loadingCalendar || !state.calendar;
    if (loading) {
      els.statWorkouts.textContent = "—";
      els.statVolume.textContent = "—";
      els.statDays.textContent = "—";
      return;
    }
    const calendar = state.calendar;
    els.statWorkouts.textContent = formatInt(calendar.total_workouts);
    els.statVolume.textContent = formatVolumeCompact(calendar.total_volume_kg);
    els.statDays.textContent = formatInt((calendar.days || []).length);
  }

  // -------------------------------------------------------------------------
  // Отрисовка: календарь
  // -------------------------------------------------------------------------

  function renderCalendar() {
    const grid = els.calendarGrid;
    grid.replaceChildren();

    const loading = state.initialLoading || state.loadingCalendar || !state.calendar;
    if (loading) {
      els.calendarSummary.textContent = "Загружаем расписание…";
      const fragment = document.createDocumentFragment();
      for (let i = 0; i < 35; i += 1) {
        const cell = document.createElement("div");
        cell.className = "calendar-day is-skeleton";
        cell.setAttribute("aria-hidden", "true");
        fragment.appendChild(cell);
      }
      grid.appendChild(fragment);
      return;
    }

    const calendar = state.calendar;
    const totalWorkouts = Number(calendar.total_workouts) || 0;
    if (totalWorkouts > 0) {
      els.calendarSummary.textContent =
        `${formatInt(totalWorkouts)} ${trainingWord(totalWorkouts)} · ${formatVolume(calendar.total_volume_kg)}`;
    } else {
      els.calendarSummary.textContent = "В этом месяце тренировок пока нет";
    }

    const year = state.viewYear;
    const month = state.viewMonth;
    const firstDay = new Date(Date.UTC(year, month - 1, 1));
    const firstWeekday = weekdayIndexMondayFirst(firstDay.getUTCDay());
    const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
    const totalCells = Math.ceil((firstWeekday + daysInMonth) / 7) * 7;
    const fragment = document.createDocumentFragment();

    for (let index = 0; index < totalCells; index += 1) {
      const dayOffset = index - firstWeekday;
      const date = new Date(Date.UTC(year, month - 1, dayOffset + 1));
      const cellYear = date.getUTCFullYear();
      const cellMonth = date.getUTCMonth() + 1;
      const cellDay = date.getUTCDate();
      const iso = isoDate(cellYear, cellMonth, cellDay);
      const isCurrentMonth = cellYear === year && cellMonth === month;
      const dayInfo = isCurrentMonth ? state.daysByDate.get(iso) : null;
      const hasWorkout = Boolean(dayInfo && dayInfo.workouts > 0);
      const column = index % 7;

      const classes = ["calendar-day"];
      if (!isCurrentMonth) classes.push("is-outside");
      if (column >= 5) classes.push("is-weekend");
      if (iso === TODAY_ISO) classes.push("is-today");
      const kinds = hasWorkout ? dayKindList(dayInfo) : [];
      if (hasWorkout) {
        classes.push("is-training");
        if (kinds.length === 1) classes.push(`kind-${kinds[0]}`);
        if (kinds.length > 1) classes.push("has-multi-kinds");
      }
      const isSelected = hasWorkout && state.selectedDate === iso;
      if (isSelected) classes.push("is-selected");

      let cell;
      if (hasWorkout) {
        cell = document.createElement("button");
        cell.type = "button";
        cell.dataset.date = iso;
        cell.setAttribute("aria-pressed", isSelected ? "true" : "false");
        const count = dayInfo.workouts;
        const kindNames = kinds.map((kind) => KIND_META[kind].label).join(", ");
        cell.setAttribute(
          "aria-label",
          `${formatFullDate(iso)} — ${count} ${trainingWord(count)}, ${kindNames}, `
            + `тоннаж ${formatVolume(dayInfo.volume_kg)}. `
            + (isSelected ? "Сбросить фильтр по дню" : "Показать тренировки за этот день"),
        );
        cell.title = `${formatFullDate(iso)} · ${kindNames} · ${formatVolume(dayInfo.volume_kg)}`;
        // Заглушка: цвет квадратика зависит от вида тренировки (у нескольких
        // видов в один день — диагональный градиент из их цветов).
        cell.style.setProperty("--day-bg", dayBackground(kinds));
      } else {
        cell = document.createElement("span");
        if (isCurrentMonth && iso === TODAY_ISO) {
          cell.setAttribute("aria-current", "date");
        }
      }
      cell.className = classes.join(" ");

      const number = document.createElement("span");
      number.className = "day-number";
      number.textContent = String(cellDay);
      cell.appendChild(number);

      if (hasWorkout) {
        // Символы видов тренировок (🏋️ / 🏐 / 🤸) — дублируют цвет для
        // доступности и наглядности; для нескольких видов показываем все.
        const symbols = document.createElement("span");
        symbols.className = "day-kinds";
        symbols.setAttribute("aria-hidden", "true");
        (kinds.length ? kinds : ["gym"]).forEach((kind) => {
          const symbol = document.createElement("span");
          symbol.className = "day-kind-symbol";
          symbol.textContent = KIND_META[kind].symbol;
          symbols.appendChild(symbol);
        });
        cell.appendChild(symbols);
      }

      fragment.appendChild(cell);
    }

    grid.appendChild(fragment);
  }

  // -------------------------------------------------------------------------
  // Отрисовка: журнал тренировок
  // -------------------------------------------------------------------------

  function renderWorkoutSkeleton() {
    const tbody = els.workoutsBody;
    tbody.replaceChildren();
    const fragment = document.createDocumentFragment();
    for (let i = 0; i < 3; i += 1) {
      const row = document.createElement("tr");
      row.className = "skeleton-row";
      const classes = ["date-line", "exercise-line", "chip-line", "volume-line"];
      classes.forEach((className) => {
        const td = document.createElement("td");
        const bar = document.createElement("div");
        bar.className = `skeleton ${className}`;
        td.appendChild(bar);
        row.appendChild(td);
      });
      fragment.appendChild(row);
    }
    tbody.appendChild(fragment);
  }

  function renderEmptyState() {
    if (state.selectedDate) {
      els.emptyTitle.textContent = "За этот день тренировок нет";
      els.emptyText.textContent = "Выберите другой отмеченный день в календаре или вернитесь ко всему журналу.";
      els.emptyExample.hidden = true;
      els.emptyActionBtn.hidden = false;
    } else {
      els.emptyTitle.textContent = "Пока ни одной тренировки";
      els.emptyText.textContent = state.user
        ? "Отправьте боту сообщение с тренировкой — она появится здесь, а день отметится в календаре."
        : "Как только вы отправите боту первую тренировку, она появится здесь, а день отметится в календаре.";
      els.emptyExample.hidden = false;
      els.emptyActionBtn.hidden = true;
    }
  }

  function createSetChip(group) {
    const chip = document.createElement("span");
    chip.className = "set-chip";
    const weightValue = Number(group.weight_kg) || 0;
    const setsWord = `${group.sets} ${pluralRu(group.sets, "подход", "подхода", "подходов")}`;
    const repsWord = `${group.reps} ${pluralRu(group.reps, "повторение", "повторения", "повторений")}`;
    const title = weightValue > 0
      ? `${formatWeight(group.weight_kg)} кг · ${setsWord} × ${repsWord}`
      : `Свой вес · ${setsWord} × ${repsWord}`;
    chip.title = title;
    chip.setAttribute("aria-label", title);

    const timesOne = document.createElement("span");
    timesOne.className = "chip-x";
    timesOne.textContent = "×";
    timesOne.setAttribute("aria-hidden", "true");

    const sets = document.createElement("span");
    sets.className = "chip-num";
    sets.textContent = String(group.sets);

    const timesTwo = document.createElement("span");
    timesTwo.className = "chip-x";
    timesTwo.textContent = "×";
    timesTwo.setAttribute("aria-hidden", "true");

    const reps = document.createElement("span");
    reps.className = "chip-num";
    reps.textContent = String(group.reps);

    if (weightValue <= 0) {
      // Упражнение с собственным весом: показываем «подходы × повторы».
      chip.classList.add("set-chip--bodyweight");
      chip.append(sets, timesOne, reps);
      return chip;
    }

    const weight = document.createElement("span");
    weight.className = "chip-weight";
    weight.textContent = `${formatWeight(group.weight_kg)} кг`;

    chip.append(weight, timesOne, sets, timesTwo, reps);
    return chip;
  }

  function renderWorkoutRows(workouts) {
    const tbody = els.workoutsBody;
    tbody.replaceChildren();
    const fragment = document.createDocumentFragment();

    workouts.forEach((workout) => {
      const exercises = Array.isArray(workout.exercises) ? workout.exercises : [];
      const isMarker = exercises.length === 0;
      const rows = isMarker ? [null] : exercises;
      const meta = kindMeta(workout.kind);
      const kindLabel = workout.kind_label || meta.label;

      rows.forEach((exercise, index) => {
        const row = document.createElement("tr");
        row.className = "workout-row";
        if (index === 0) row.classList.add("workout-start");
        if (index === rows.length - 1) row.classList.add("workout-end");

        if (index === 0) {
          const dateCell = document.createElement("td");
          dateCell.className = "date-cell";
          dateCell.rowSpan = rows.length;
          dateCell.title = formatFullDate(workout.performed_on);

          const dateTop = document.createElement("div");
          dateTop.className = "date-top";

          const parts = dateBadgeParts(workout.performed_on);
          const day = document.createElement("span");
          day.className = "date-day";
          day.textContent = String(parts.day);

          const caption = document.createElement("div");
          caption.className = "date-caption";
          const month = document.createElement("span");
          month.className = "date-month";
          month.textContent = parts.month;
          const weekday = document.createElement("span");
          weekday.className = "date-weekday";
          weekday.textContent = parts.weekday;
          caption.append(month, weekday);
          dateTop.append(day, caption);

          const kindBadge = document.createElement("span");
          kindBadge.className = "date-kind";
          kindBadge.textContent = `${meta.symbol} ${kindLabel}`;
          kindBadge.style.background = meta.color;

          const total = document.createElement("span");
          total.className = "date-total";
          const hasVolume = Number(workout.total_volume_kg) > 0;
          total.textContent = hasVolume ? formatVolume(workout.total_volume_kg) : "без тоннажа";

          dateCell.append(dateTop, kindBadge, total);
          row.appendChild(dateCell);
        }

        const exerciseCell = document.createElement("td");
        exerciseCell.className = "exercise-cell";
        const setsCell = document.createElement("td");
        setsCell.className = "sets-cell";
        const setList = document.createElement("div");
        setList.className = "set-list";
        const volumeCell = document.createElement("td");
        volumeCell.className = "volume-cell";

        if (isMarker) {
          // Тренировка-отметка: «Волейбол», «Зал», «Свой вес».
          const markerName = document.createElement("div");
          markerName.className = "exercise-name";
          markerName.textContent = `${meta.symbol} ${kindLabel}`;
          exerciseCell.appendChild(markerName);
          if (workout.note) {
            const note = document.createElement("div");
            note.className = "workout-note";
            note.textContent = workout.note;
            exerciseCell.appendChild(note);
          }
          const chip = document.createElement("span");
          chip.className = "set-chip set-chip--marker";
          chip.textContent = "отмечено";
          setList.appendChild(chip);
          setsCell.appendChild(setList);
          const dash = document.createElement("span");
          dash.className = "volume-value volume-empty";
          dash.textContent = "—";
          volumeCell.appendChild(dash);
        } else {
          const exerciseName = document.createElement("div");
          exerciseName.className = "exercise-name";
          exerciseName.textContent = exercise.name;
          exerciseCell.appendChild(exerciseName);
          if (index === 0 && workout.note) {
            const note = document.createElement("div");
            note.className = "workout-note";
            note.textContent = workout.note;
            exerciseCell.appendChild(note);
          }

          (exercise.groups || []).forEach((group) => {
            setList.appendChild(createSetChip(group));
          });
          setsCell.appendChild(setList);

          const volume = Number(exercise.total_volume_kg) || 0;
          const volumeValue = document.createElement("span");
          volumeValue.className = volume > 0 ? "volume-value" : "volume-value volume-empty";
          volumeValue.textContent = volume > 0 ? formatInt(volume) : "—";
          volumeCell.appendChild(volumeValue);
          if (volume > 0) {
            const volumeUnit = document.createElement("span");
            volumeUnit.className = "volume-unit";
            volumeUnit.textContent = "кг";
            volumeCell.appendChild(volumeUnit);
          }
        }

        row.append(exerciseCell, setsCell, volumeCell);
        fragment.appendChild(row);
      });
    });

    tbody.appendChild(fragment);
  }

  function renderWorkouts() {
    const isLoading = state.initialLoading || state.loadingWorkouts;
    const hasError = Boolean(state.tableError) && !isLoading;
    const items = state.workouts;

    els.loadMoreBtn.hidden = true;
    els.tableFooter.hidden = true;

    if (isLoading) {
      els.tableWrap.hidden = false;
      els.emptyState.hidden = true;
      els.tableError.hidden = true;
      els.tableMeta.textContent = state.selectedDate
        ? `Загружаем тренировки за ${formatDayMonthGen(state.selectedDate)}…`
        : "Загружаем тренировки…";
      renderWorkoutSkeleton();
      return;
    }

    if (hasError) {
      els.tableWrap.hidden = true;
      els.emptyState.hidden = true;
      els.tableError.hidden = false;
      els.tableErrorText.textContent = state.tableError;
      els.tableMeta.textContent = "";
      return;
    }

    els.tableError.hidden = true;

    if (items.length === 0) {
      els.tableWrap.hidden = true;
      els.emptyState.hidden = false;
      els.tableMeta.textContent = state.selectedDate
        ? `За ${formatDayMonthGen(state.selectedDate)} тренировок нет`
        : "Пока нет записей";
      renderEmptyState();
      return;
    }

    els.emptyState.hidden = true;
    els.tableWrap.hidden = false;

    const total = Number(state.total) || 0;
    const shown = items.length;
    const suffix = shown < total ? ` · показано ${shown}` : "";
    if (state.selectedDate) {
      els.tableMeta.textContent =
        `${formatInt(total)} ${trainingWord(total)} за ${formatDayMonthGen(state.selectedDate)}${suffix}`;
    } else {
      els.tableMeta.textContent = `${formatInt(total)} ${trainingWord(total)} в журнале${suffix}`;
    }

    renderWorkoutRows(items);

    if (shown < total) {
      els.tableFooter.hidden = false;
      els.loadMoreBtn.hidden = false;
      els.loadMoreBtn.disabled = state.loadingMore;
      els.loadMoreBtn.textContent = state.loadingMore
        ? "Загружаем…"
        : `Показать ещё · ${formatInt(total - shown)}`;
    }
  }

  function renderAll() {
    renderPeriodLabels();
    renderStats();
    renderCalendar();
    renderWorkouts();
  }

  // -------------------------------------------------------------------------
  // Загрузка данных
  // -------------------------------------------------------------------------

  let toastTimer = null;
  function showToast(message) {
    els.toast.textContent = message;
    els.toast.classList.add("is-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      els.toast.classList.remove("is-visible");
    }, 4200);
  }

  function resetStats() {
    els.statWorkouts.textContent = "—";
    els.statVolume.textContent = "—";
    els.statDays.textContent = "—";
  }

  function showGlobalError(error) {
    els.layout.hidden = true;
    els.globalError.hidden = false;

    if (error && error.status === 409) {
      els.globalErrorTitle.textContent = "Не удалось выбрать дневник";
      els.globalErrorText.textContent = error.message;
    } else if (error && error.status === 0) {
      els.globalErrorTitle.textContent = "Сервер недоступен";
      els.globalErrorText.textContent =
        "Не удалось связаться с сервером. Проверьте подключение и попробуйте ещё раз.";
    } else {
      els.globalErrorTitle.textContent = "Не удалось загрузить данные";
      els.globalErrorText.textContent = error && error.message
        ? `${error.message}. Попробуйте ещё раз.`
        : "Проверьте подключение и попробуйте ещё раз.";
    }
    resetStats();
  }

  function hideGlobalError() {
    els.globalError.hidden = true;
  }

  async function loadWorkouts({ append = false } = {}) {
    if (append) {
      if (state.loadingWorkouts || state.loadingMore) return;
      state.loadingMore = true;
      renderWorkouts();
    } else {
      state.loadingWorkouts = true;
      state.tableError = null;
      state.workouts = [];
      state.total = 0;
      renderWorkouts();
    }

    const params = {
      limit: PAGE_LIMIT,
      offset: append ? state.workouts.length : 0,
    };
    if (state.selectedDate) {
      params.date = state.selectedDate;
    }

    try {
      const payload = await apiGet("/api/workouts", params);
      if (append) {
        state.workouts = state.workouts.concat(payload.items || []);
      } else {
        state.workouts = payload.items || [];
      }
      state.total = Number(payload.total) || 0;
      if (payload.user) state.user = payload.user;
      state.tableError = null;
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        state.loadingWorkouts = false;
        state.loadingMore = false;
        showGlobalError(error);
        return;
      }
      if (append) {
        showToast("Не удалось догрузить тренировки. Попробуйте ещё раз.");
      } else {
        state.tableError = error instanceof ApiError
          ? `${error.message}. Попробуйте ещё раз.`
          : "Не удалось загрузить тренировки. Попробуйте ещё раз.";
      }
    } finally {
      state.loadingWorkouts = false;
      state.loadingMore = false;
    }

    renderWorkouts();
  }

  async function selectDate(date) {
    if (state.initialLoading || state.loadingWorkouts || state.loadingCalendar) return;
    state.selectedDate = date;
    renderPeriodLabels();
    renderCalendar();
    await loadWorkouts();
  }

  async function clearDateFilter() {
    if (!state.selectedDate || state.loadingCalendar) return;
    state.selectedDate = null;
    renderPeriodLabels();
    renderCalendar();
    await loadWorkouts();
  }

  async function switchMonth(targetYear, targetMonth) {
    if (state.initialLoading || state.loadingCalendar) return;
    if (targetYear === state.viewYear && targetMonth === state.viewMonth) return;

    const previous = {
      year: state.viewYear,
      month: state.viewMonth,
      selectedDate: state.selectedDate,
    };
    state.viewYear = targetYear;
    state.viewMonth = targetMonth;
    state.selectedDate = null;
    state.loadingCalendar = true;

    renderPeriodLabels();
    renderStats();
    renderCalendar();
    renderWorkouts();

    try {
      const calendar = await apiGet("/api/calendar", {
        year: targetYear,
        month: targetMonth,
      });
      applyCalendar(calendar);
      state.loadingCalendar = false;

      if (previous.selectedDate) {
        renderPeriodLabels();
        renderStats();
        renderCalendar();
        await loadWorkouts();
      } else {
        renderAll();
      }
    } catch (error) {
      state.loadingCalendar = false;
      state.viewYear = previous.year;
      state.viewMonth = previous.month;
      state.selectedDate = previous.selectedDate;

      if (error instanceof ApiError && error.status === 409) {
        showGlobalError(error);
        return;
      }
      renderAll();
      showToast("Не удалось загрузить календарь. Попробуйте ещё раз.");
    }
  }

  function changeMonth(delta) {
    const target = addMonths(state.viewYear, state.viewMonth, delta);
    switchMonth(target.year, target.month);
  }

  async function goToToday() {
    if (state.initialLoading || state.loadingCalendar) return;
    if (state.viewYear === TODAY.year && state.viewMonth === TODAY.month) {
      if (state.selectedDate) {
        await clearDateFilter();
      }
      return;
    }
    await switchMonth(TODAY.year, TODAY.month);
  }

  async function refreshAll() {
    if (
      state.refreshing
      || state.initialLoading
      || state.loadingCalendar
      || state.loadingWorkouts
    ) {
      return;
    }
    state.refreshing = true;
    els.refreshBtn.classList.add("is-spinning");
    els.refreshBtn.disabled = true;

    const limit = Math.min(100, Math.max(PAGE_LIMIT, state.workouts.length));
    const workoutParams = { limit, offset: 0 };
    if (state.selectedDate) {
      workoutParams.date = state.selectedDate;
    }

    try {
      const [calendar, workouts] = await Promise.all([
        apiGet("/api/calendar", { year: state.viewYear, month: state.viewMonth }),
        apiGet("/api/workouts", workoutParams),
      ]);
      applyCalendar(calendar);
      state.workouts = workouts.items || [];
      state.total = Number(workouts.total) || 0;
      if (workouts.user) state.user = workouts.user;
      state.tableError = null;
      renderAll();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        showGlobalError(error);
        return;
      }
      showToast("Не удалось обновить данные. Попробуйте ещё раз.");
    } finally {
      state.refreshing = false;
      els.refreshBtn.classList.remove("is-spinning");
      els.refreshBtn.disabled = false;
    }
  }

  async function bootstrap() {
    hideGlobalError();
    els.layout.hidden = false;

    state.viewYear = TODAY.year;
    state.viewMonth = TODAY.month;
    state.selectedDate = null;
    state.initialLoading = true;
    state.loadingCalendar = false;
    state.loadingWorkouts = false;
    state.loadingMore = false;
    state.refreshing = false;
    state.calendar = null;
    state.daysByDate = new Map();
    state.workouts = [];
    state.total = 0;
    state.tableError = null;

    renderAll();

    try {
      const [calendar, workouts] = await Promise.all([
        apiGet("/api/calendar", { year: state.viewYear, month: state.viewMonth }),
        apiGet("/api/workouts", { limit: PAGE_LIMIT, offset: 0 }),
      ]);
      applyCalendar(calendar);
      state.workouts = workouts.items || [];
      state.total = Number(workouts.total) || 0;
      state.user = calendar.user || workouts.user || null;
    } catch (error) {
      state.initialLoading = false;
      showGlobalError(error);
      return;
    }

    state.initialLoading = false;
    renderAll();
  }

  // -------------------------------------------------------------------------
  // События
  // -------------------------------------------------------------------------

  els.calendarPrevBtn.addEventListener("click", () => changeMonth(-1));
  els.calendarNextBtn.addEventListener("click", () => changeMonth(1));
  els.calendarTodayBtn.addEventListener("click", () => goToToday());

  els.calendarGrid.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-date]");
    if (!button || !els.calendarGrid.contains(button)) return;
    const date = button.dataset.date;
    if (state.selectedDate === date) {
      clearDateFilter();
    } else {
      selectDate(date);
    }
  });

  els.clearFilterBtn.addEventListener("click", () => clearDateFilter());
  els.emptyActionBtn.addEventListener("click", () => clearDateFilter());
  els.refreshBtn.addEventListener("click", () => refreshAll());
  els.globalRetryBtn.addEventListener("click", () => bootstrap());
  els.tableRetryBtn.addEventListener("click", () => loadWorkouts());
  els.loadMoreBtn.addEventListener("click", () => {
    if (!state.loadingMore && state.workouts.length < state.total) {
      loadWorkouts({ append: true });
    }
  });

  bootstrap();
})();
