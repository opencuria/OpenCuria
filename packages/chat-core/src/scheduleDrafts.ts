/**
 * Schedule drafts behind the web and native editors: friendly modes (once,
 * set times, intervals, cron) stored as the backend's once, daily/weekly or
 * cron recurrences, with previews and descriptions.
 */
import { firstAndLast, lastItem } from "./lists";
import {
  cronWallTimes,
  describeCron,
  describeCronWeekdays,
  formatClock,
  nextCronOccurrences,
  parseCron,
  parseCronWeekdays,
  splitCronExpressions,
  validateCronExpression,
} from "./scheduleCron";
import {
  CLOCK,
  hourAndMinute,
  isValidDate,
  isValidTimeZone,
  nextDateAt,
  onceOccurrence,
  type ScheduledTask,
} from "./scheduledTasks";

/** Stored schedule fields of a task. */
export type ScheduleFields = Pick<
  ScheduledTask,
  "recurrence" | "weekdays" | "local_time" | "cron_expression" | "run_date"
>;

export type ScheduleMode = "once" | "times" | "interval" | "cron";

export const INTERVAL_OPTIONS = [
  { value: "5m", label: "5 minutes", minutes: 5 },
  { value: "10m", label: "10 minutes", minutes: 10 },
  { value: "15m", label: "15 minutes", minutes: 15 },
  { value: "20m", label: "20 minutes", minutes: 20 },
  { value: "30m", label: "30 minutes", minutes: 30 },
  { value: "1h", label: "hour", minutes: 60 },
  { value: "2h", label: "2 hours", minutes: 120 },
  { value: "3h", label: "3 hours", minutes: 180 },
  { value: "4h", label: "4 hours", minutes: 240 },
  { value: "6h", label: "6 hours", minutes: 360 },
  { value: "8h", label: "8 hours", minutes: 480 },
  { value: "12h", label: "12 hours", minutes: 720 },
] as const;

export const CRON_PRESETS = [
  { label: "Every 15 minutes", expression: "*/15 * * * *" },
  { label: "Hourly on weekdays, 9–17", expression: "0 9-17 * * 1-5" },
  { label: "Twice a day", expression: "0 9,17 * * *" },
  { label: "1st of every month", expression: "0 9 1 * *" },
] as const;

export const MAX_SCHEDULE_TIMES = 24;

/** Most runs a day before an editor warns that each one starts a new chat. */
export const FREQUENT_RUNS_PER_DAY = 48;

export interface ScheduleDraft {
  mode: ScheduleMode;
  /** Local YYYY-MM-DD date; used by `once` together with the first time. */
  date: string;
  /** 0 = Monday … 6 = Sunday; used by `times` and `interval`. */
  weekdays: number[];
  /** HH:MM wall-clock times; used by `times`, the first one by `once`. */
  times: string[];
  interval: string;
  window_enabled: boolean;
  /** Active hours for `interval`: start hour 0-23, end hour 1-24. */
  window_start: number;
  window_end: number;
  cron_expression: string;
}

export type ScheduleDraftErrors = Partial<
  Record<"date" | "weekdays" | "times" | "window" | "cron_expression", string>
>;

const ALL_DAYS = [0, 1, 2, 3, 4, 5, 6];

/** New tasks run once, at the next 09:00 in `timezone`. */
export function defaultScheduleDraft(
  timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
): ScheduleDraft {
  return {
    mode: "once",
    date: nextDateAt("09:00", timezone),
    weekdays: [...ALL_DAYS],
    times: ["09:00"],
    interval: "1h",
    window_enabled: false,
    window_start: 9,
    window_end: 17,
    cron_expression: "",
  };
}

/**
 * Cron day-of-week field for UI weekdays (0 = Monday); ranges for ≥3 days.
 * @internal Exported for its tests.
 */
export function cronWeekdayField(weekdays: number[]): string {
  const days = [...new Set(weekdays.map((day) => (day + 1) % 7))].sort(
    (a, b) => a - b,
  );
  if (days.length >= 7) return "*";
  return consecutiveRuns(days)
    .flatMap((run) => {
      if (run.length < 3) return run.map(String);
      const [first, last] = firstAndLast(run);
      return [`${String(first)}-${String(last)}`];
    })
    .join(",");
}

/** Sorted numbers split into runs of consecutive values. */
function consecutiveRuns(values: readonly number[]): number[][] {
  const runs: number[][] = [];
  for (const value of values) {
    const run = lastItem(runs);
    if (run && lastItem(run) === value - 1) run.push(value);
    else runs.push([value]);
  }
  return runs;
}

function uiWeekdays(field: string): number[] | null {
  if (field === "*") return [...ALL_DAYS];
  try {
    const days = parseCronWeekdays(field);
    return [...new Set([...days].map((day) => (day + 6) % 7))].sort(
      (a, b) => a - b,
    );
  } catch {
    return null;
  }
}

function sortedTimes(times: string[]): string[] {
  return [...new Set(times)].sort();
}

function intervalMinutes(value: string): number {
  return (
    INTERVAL_OPTIONS.find((option) => option.value === value)?.minutes ?? 60
  );
}

/** A one-time run as its yearly date and time. */
function onceCron(draft: ScheduleDraft): string {
  const time = draft.times[0] ?? "";
  if (!CLOCK.test(time) || !isValidDate(draft.date)) return "";
  const [, month, day] = draft.date.split("-").map(Number);
  const [hour, minute] = hourAndMinute(time);
  return `${String(minute)} ${String(hour)} ${String(day)} ${String(month)} *`;
}

function intervalCron(draft: ScheduleDraft, days: string): string {
  const every = intervalMinutes(draft.interval);
  const {
    window_enabled: windowed,
    window_start: start,
    window_end: end,
  } = draft;
  if (every >= 60) {
    const hours = windowed
      ? `${String(start)}-${String(Math.min(end, 23))}`
      : "*";
    return `0 ${hours}/${String(every / 60)} * * ${days}`;
  }
  const hours = !windowed
    ? "*"
    : end - 1 === start
      ? String(start)
      : `${String(start)}-${String(end - 1)}`;
  return `*/${String(every)} ${hours} * * ${days}`;
}

function timesCron(draft: ScheduleDraft, days: string): string {
  const minutesByHour = new Map<number, number[]>();
  for (const time of sortedTimes(
    draft.times.filter((value) => CLOCK.test(value)),
  )) {
    const [hour, minute] = hourAndMinute(time);
    minutesByHour.set(hour, [...(minutesByHour.get(hour) ?? []), minute]);
  }
  // Hours sharing the same minutes collapse into one expression.
  const groups = new Map<string, number[]>();
  for (const [hour, minutes] of minutesByHour) {
    const key = minutes.join(",");
    groups.set(key, [...(groups.get(key) ?? []), hour]);
  }
  return [...groups]
    .map(([minutes, hours]) => `${minutes} ${hours.join(",")} * * ${days}`)
    .join("; ");
}

/**
 * Build the cron expression equivalent to a draft in any mode. A one-time run
 * maps to its yearly date and time, a starting point for the cron editor.
 */
export function scheduleDraftToCron(draft: ScheduleDraft): string {
  if (draft.mode === "cron")
    return splitCronExpressions(draft.cron_expression).join("; ");
  if (draft.mode === "once") return onceCron(draft);
  const days = cronWeekdayField(draft.weekdays);
  return draft.mode === "interval"
    ? intervalCron(draft, days)
    : timesCron(draft, days);
}

/** Clock times of a minute and an hour list, or null when one is out of range. */
function clockTimes(minutesField: string, hoursField: string): string[] | null {
  const times: string[] = [];
  for (const hour of hoursField.split(",").map(Number)) {
    for (const minute of minutesField.split(",").map(Number)) {
      if (hour > 23 || minute > 59) return null;
      times.push(formatClock(hour, minute));
    }
  }
  return times;
}

const TIMES_PART = /^(\d+(?:,\d+)*) (\d+(?:,\d+)*) \* \* (\S+)$/;

/** Day field and clock times of one set-times expression, or null. */
function timesPart(part: string): { days: string; times: string[] } | null {
  const match = TIMES_PART.exec(part);
  if (!match) return null;
  const [, minutesField = "", hoursField = "", days = ""] = match;
  const times = clockTimes(minutesField, hoursField);
  return times && { days, times };
}

function parseTimesDraft(parts: string[]): ScheduleDraft | null {
  let dayField: string | null = null;
  const times: string[] = [];
  for (const part of parts) {
    const parsed = timesPart(part);
    if (!parsed || (dayField !== null && dayField !== parsed.days)) return null;
    dayField = parsed.days;
    times.push(...parsed.times);
  }
  const weekdays = dayField === null ? null : uiWeekdays(dayField);
  if (!weekdays?.length || times.length > MAX_SCHEDULE_TIMES) return null;
  return {
    ...defaultScheduleDraft(),
    mode: "times",
    weekdays,
    times: sortedTimes(times),
  };
}

/** Cadence, hour field and day field of an interval expression. */
function intervalParts(part: string): {
  every: number;
  hourField: string;
  dayField: string;
  minutely: boolean;
} | null {
  const minutely = /^\*\/(\d+) (\*|\d+|\d+-\d+) \* \* (\S+)$/.exec(part);
  if (minutely) {
    const [, every = "", hourField = "", dayField = ""] = minutely;
    return { every: Number(every), hourField, dayField, minutely: true };
  }
  const hourly = /^0 (\*|\d+-\d+)\/(\d+) \* \* (\S+)$/.exec(part);
  if (!hourly) return null;
  const [, hourField = "", hours = "", dayField = ""] = hourly;
  return { every: Number(hours) * 60, hourField, dayField, minutely: false };
}

function parseIntervalDraft(part: string): ScheduleDraft | null {
  const parsed = intervalParts(part);
  if (!parsed) return null;
  const option = INTERVAL_OPTIONS.find((item) => item.minutes === parsed.every);
  const weekdays = uiWeekdays(parsed.dayField);
  if (!option || !weekdays?.length) return null;
  const draft: ScheduleDraft = {
    ...defaultScheduleDraft(),
    mode: "interval",
    interval: option.value,
    weekdays,
  };
  if (parsed.hourField !== "*") {
    const [start = 0, last = start] = parsed.hourField.split("-").map(Number);
    draft.window_enabled = true;
    draft.window_start = start;
    draft.window_end = parsed.minutely ? last + 1 : last;
  }
  return draft;
}

/** Derive the friendliest editor mode that reproduces a stored schedule. */
export function scheduleDraftFromTask(task: ScheduleFields): ScheduleDraft {
  if (task.recurrence === "once") {
    return {
      ...defaultScheduleDraft(),
      mode: "once",
      date: task.run_date ?? "",
      times: [task.local_time],
    };
  }
  if (task.recurrence !== "cron") {
    return {
      ...defaultScheduleDraft(),
      mode: "times",
      weekdays:
        task.recurrence === "daily" ? [...ALL_DAYS] : [...task.weekdays],
      times: [task.local_time],
    };
  }
  const parts = splitCronExpressions(task.cron_expression);
  const canonical = parts.join("; ");
  const [only] = parts;
  for (const candidate of [
    parts.length === 1 && only !== undefined ? parseIntervalDraft(only) : null,
    parseTimesDraft(parts),
  ]) {
    if (candidate && scheduleDraftToCron(candidate) === canonical)
      return candidate;
  }
  return {
    ...defaultScheduleDraft(),
    mode: "cron",
    cron_expression: canonical,
  };
}

/**
 * Switch an editor to another mode. The cron editor starts from the current
 * cadence, and a one-time run moves to the next occurrence of its time when
 * its date has passed.
 */
export function scheduleDraftWithMode(
  draft: ScheduleDraft,
  mode: ScheduleMode,
  timezone: string,
  now = new Date(),
): ScheduleDraft {
  if (mode === draft.mode) return draft;
  const next: ScheduleDraft = { ...draft, mode };
  if (mode === "cron" && !draft.cron_expression.trim())
    next.cron_expression = scheduleDraftToCron(draft);
  if (mode === "once") {
    const time = draft.times[0] ?? "09:00";
    const at = onceOccurrence(draft.date, time, timezone);
    if (!at || at <= now) next.date = nextDateAt(time, timezone, now);
  }
  return next;
}

/** A time to add to a list: an hour after the latest one, else noon. */
export function nextScheduleTime(times: string[]): string {
  const last = [...times].sort().pop() ?? "08:00";
  const hour = Math.min(Number(last.slice(0, 2)) + 1, 23);
  const candidate = `${String(hour).padStart(2, "0")}:${last.slice(3, 5) || "00"}`;
  return times.includes(candidate) ? "12:00" : candidate;
}

function timesError(times: readonly string[]): string | undefined {
  if (!times.length) return "Add at least one time.";
  if (times.some((time) => !CLOCK.test(time))) return "Enter a valid time.";
  if (times.length > MAX_SCHEDULE_TIMES)
    return `Use at most ${String(MAX_SCHEDULE_TIMES)} times.`;
  return undefined;
}

function onceErrors(draft: ScheduleDraft): ScheduleDraftErrors {
  return {
    ...(isValidDate(draft.date) ? {} : { date: "Choose a date." }),
    ...(CLOCK.test(draft.times[0] ?? "")
      ? {}
      : { times: "Enter a valid time." }),
  };
}

function repeatingErrors(draft: ScheduleDraft): ScheduleDraftErrors {
  const errors: ScheduleDraftErrors = {};
  if (!draft.weekdays.length) errors.weekdays = "Choose at least one day.";
  if (draft.mode === "times") {
    const error = timesError(draft.times);
    if (error) errors.times = error;
  } else if (draft.window_enabled && draft.window_end <= draft.window_start) {
    errors.window = "End must be after start.";
  }
  return errors;
}

export function validateScheduleDraft(
  draft: ScheduleDraft,
): ScheduleDraftErrors {
  if (draft.mode === "once") return onceErrors(draft);
  if (draft.mode === "cron") {
    const error = validateCronExpression(draft.cron_expression);
    return error ? { cron_expression: error } : {};
  }
  return repeatingErrors(draft);
}

/**
 * Why a one-time draft cannot be saved: its wall time does not exist on that
 * date or, while enabled, has passed. Empty for other modes and for drafts or
 * zones that are invalid for another reason.
 */
export function onceScheduleError(
  draft: ScheduleDraft,
  timezone: string,
  enabled: boolean,
  now = new Date(),
): string {
  if (
    draft.mode !== "once" ||
    !isValidTimeZone(timezone) ||
    Object.keys(validateScheduleDraft(draft)).length
  )
    return "";
  const at = onceOccurrence(draft.date, draft.times[0] ?? "", timezone);
  if (!at) return "This time does not exist on that date.";
  return enabled && at <= now ? "Choose a future date and time." : "";
}

/**
 * Upcoming runs of a valid draft: a one-time run while it lies ahead,
 * otherwise the next `count` occurrences. A saved task's `next_run_at` is
 * authoritative and leads when given.
 */
export function upcomingScheduleRuns(
  draft: ScheduleDraft,
  timezone: string,
  options: { count?: number; now?: Date; nextRunAt?: string | null } = {},
): Date[] {
  if (
    !isValidTimeZone(timezone) ||
    Object.keys(validateScheduleDraft(draft)).length
  )
    return [];
  const now = options.now ?? new Date();
  if (draft.mode === "once") return upcomingOnce(draft, timezone, now);
  return upcomingCronRuns(scheduleDraftToCron(draft), timezone, {
    ...options,
    now,
  });
}

function upcomingOnce(
  draft: ScheduleDraft,
  timezone: string,
  now: Date,
): Date[] {
  const at = onceOccurrence(draft.date, draft.times[0] ?? "", timezone);
  return at && at > now ? [at] : [];
}

function upcomingCronRuns(
  cron: string,
  timezone: string,
  {
    count = 4,
    now,
    nextRunAt = null,
  }: { count?: number; now: Date; nextRunAt?: string | null },
): Date[] {
  const authoritative = nextRunAt ? new Date(nextRunAt) : null;
  if (authoritative && !Number.isNaN(authoritative.getTime()))
    return [
      authoritative,
      ...nextCronOccurrences(cron, timezone, authoritative, count - 1),
    ];
  return nextCronOccurrences(cron, timezone, now, count);
}

/** API fields for a draft; a single daily time keeps the classic format. */
export function schedulePayload(draft: ScheduleDraft): ScheduleFields {
  if (draft.mode === "once") {
    return {
      recurrence: "once",
      weekdays: [],
      local_time: draft.times[0] ?? "09:00",
      cron_expression: "",
      run_date: draft.date,
    };
  }
  const times = sortedTimes(draft.times);
  const [onlyTime] = times;
  if (draft.mode === "times" && times.length === 1 && onlyTime !== undefined) {
    const daily = ALL_DAYS.every((day) => draft.weekdays.includes(day));
    return {
      recurrence: daily ? "daily" : "weekly",
      weekdays: daily ? [] : [...draft.weekdays].sort((a, b) => a - b),
      local_time: onlyTime,
      cron_expression: "",
      run_date: null,
    };
  }
  return {
    recurrence: "cron",
    weekdays: [],
    local_time: times.find((time) => CLOCK.test(time)) ?? "09:00",
    cron_expression: scheduleDraftToCron(draft),
    run_date: null,
  };
}

/** Label for UI weekdays (0 = Monday), e.g. "Daily", "Weekdays", "Mon, Wed". */
export function describeScheduleWeekdays(weekdays: number[]): string {
  return describeCronWeekdays(weekdays.map((day) => (day + 1) % 7));
}

function hourLabel(hour: number): string {
  return `${String(hour).padStart(2, "0")}:00`;
}

/** Compact cadence label such as "Weekdays · 09:00, 14:30" or "Once · Oct 25, 2026 · 09:00". */
export function describeScheduleDraft(draft: ScheduleDraft): string {
  if (draft.mode === "cron") return describeCron(draft.cron_expression);
  if (draft.mode === "once") {
    const time = draft.times[0] ?? "";
    if (!isValidDate(draft.date)) return `Once · ${time}`;
    const day = new Intl.DateTimeFormat(undefined, {
      month: "short",
      day: "numeric",
      year: "numeric",
      timeZone: "UTC",
    }).format(new Date(`${draft.date}T00:00:00Z`));
    return `Once · ${day} · ${time}`;
  }
  const days = describeScheduleWeekdays(draft.weekdays);
  if (draft.mode === "times")
    return `${days} · ${sortedTimes(draft.times).join(", ")}`;
  const every = intervalMinutes(draft.interval);
  const cadence =
    every < 60
      ? `Every ${String(every)} min`
      : every === 60
        ? "Every hour"
        : `Every ${String(every / 60)} h`;
  const activeHours = draft.window_enabled
    ? `, ${hourLabel(draft.window_start)}–${hourLabel(draft.window_end)}`
    : "";
  return `${days} · ${cadence}${activeHours}`;
}

export function describeSchedule(task: ScheduleFields): string {
  return describeScheduleDraft(scheduleDraftFromTask(task));
}

/** Most distinct wall-clock runs on any calendar day within the next year. */
export function maxRunsPerDay(expression: string, now = new Date()): number {
  try {
    const specs = splitCronExpressions(expression).map(parseCron);
    let most = 0;
    for (let offset = 0; offset < 366; offset += 1) {
      const date = new Date(
        Date.UTC(
          now.getUTCFullYear(),
          now.getUTCMonth(),
          now.getUTCDate() + offset,
        ),
      );
      const walls = cronWallTimes(specs, {
        year: date.getUTCFullYear(),
        month: date.getUTCMonth() + 1,
        day: date.getUTCDate(),
      });
      most = Math.max(most, walls.length);
    }
    return most;
  } catch {
    return 0;
  }
}
