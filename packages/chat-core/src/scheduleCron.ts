import { consecutivePairs, firstAndLast } from "./lists";

/**
 * Five-field cron support mirroring backend/apps/scheduled_tasks/recurrence.py:
 * Vixie day-of-month/day-of-week semantics, names, macros, `;`-separated
 * expressions, and wall-clock evaluation in an IANA zone (gaps skipped,
 * ambiguous times run once at the earlier instant).
 */

export interface CronSpec {
  minutes: number[];
  hours: number[];
  days: Set<number>;
  months: Set<number>;
  /** 0 = Sunday … 6 = Saturday */
  weekdays: Set<number>;
  dayRestricted: boolean;
  weekdayRestricted: boolean;
  monthRestricted: boolean;
}

const MAX_CRON_EXPRESSIONS = 32;
const MAX_CRON_LENGTH = 1000;
const SEARCH_DAYS = 366 * 9;

const MONTH_NAMES = [
  "JAN",
  "FEB",
  "MAR",
  "APR",
  "MAY",
  "JUN",
  "JUL",
  "AUG",
  "SEP",
  "OCT",
  "NOV",
  "DEC",
];
const DAY_NAMES = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];
const MACROS: Record<string, string> = {
  "@yearly": "0 0 1 1 *",
  "@annually": "0 0 1 1 *",
  "@monthly": "0 0 1 * *",
  "@weekly": "0 0 * * 0",
  "@daily": "0 0 * * *",
  "@midnight": "0 0 * * *",
  "@hourly": "0 * * * *",
};

/** One cron field: its name for messages, value range and value names. */
interface CronField {
  label: string;
  low: number;
  high: number;
  names?: readonly string[];
  /** Value of the first name (months count from 1). */
  nameOffset?: number;
}

const MINUTE: CronField = { label: "minute", low: 0, high: 59 };
const HOUR: CronField = { label: "hour", low: 0, high: 23 };
const DAY_OF_MONTH: CronField = { label: "day-of-month", low: 1, high: 31 };
const MONTH: CronField = {
  label: "month",
  low: 1,
  high: 12,
  names: MONTH_NAMES,
  nameOffset: 1,
};
const DAY_OF_WEEK: CronField = {
  label: "day-of-week",
  low: 0,
  high: 7,
  names: DAY_NAMES,
};

const capitalize = (text: string): string =>
  text.charAt(0).toUpperCase() + text.slice(1);

function parseValue(raw: string, field: CronField): number {
  const named = field.names?.indexOf(raw.toUpperCase()) ?? -1;
  if (named >= 0) return named + (field.nameOffset ?? 0);
  if (!/^\d+$/.test(raw))
    throw new Error(`Invalid ${field.label} value “${raw}”.`);
  return Number(raw);
}

function parseStep(stepRaw: string | undefined, label: string): number {
  if (stepRaw === undefined) return 1;
  if (!/^\d+$/.test(stepRaw) || Number(stepRaw) < 1)
    throw new Error(`Invalid step “/${stepRaw}” in the ${label} field.`);
  return Number(stepRaw);
}

/** First and last value of one list item's range (before its step). */
function itemRange(
  base: string,
  stepped: boolean,
  field: CronField,
): [start: number, end: number] {
  if (base === "*" || base === "?") return [field.low, field.high];
  if (base.includes("-")) {
    const [startRaw = "", endRaw = ""] = base.split("-", 2);
    return [parseValue(startRaw, field), parseValue(endRaw, field)];
  }
  const start = parseValue(base, field);
  return [start, stepped ? field.high : start];
}

function parseCronItem(part: string, field: CronField): number[] {
  const { label, low, high } = field;
  if (!part) throw new Error(`Empty list item in the ${label} field.`);
  const [base = "", stepRaw, extra] = part.split("/");
  if (extra !== undefined)
    throw new Error(`Invalid step in the ${label} field.`);
  const step = parseStep(stepRaw, label);
  const [start, end] = itemRange(base, stepRaw !== undefined, field);
  if (start < low || start > high || end < low || end > high) {
    throw new Error(
      `${capitalize(label)} values must be between ${String(low)} and ${String(high)}.`,
    );
  }
  if (start > end)
    throw new Error(`Invalid range “${base}” in the ${label} field.`);
  const values: number[] = [];
  for (let value = start; value <= end; value += step) values.push(value);
  return values;
}

function parseCronField(raw: string, field: CronField): Set<number> {
  return new Set(raw.split(",").flatMap((part) => parseCronItem(part, field)));
}

/** Days of a cron day-of-week field (0 and 7 = Sunday … 6 = Saturday). */
export function parseCronWeekdays(raw: string): Set<number> {
  return parseCronField(raw, DAY_OF_WEEK);
}

const sortNumbers = (values: Iterable<number>): number[] =>
  [...values].sort((a, b) => a - b);

export function parseCron(expression: string): CronSpec {
  let text = expression.trim().split(/\s+/).join(" ");
  text = MACROS[text.toLowerCase()] ?? text;
  const fields = text.split(" ");
  if (fields.length !== 5) {
    throw new Error(
      "Use 5 fields: minute hour day-of-month month day-of-week.",
    );
  }
  const [minute, hour, dom, month, dow] = fields as [
    string,
    string,
    string,
    string,
    string,
  ];
  const weekdays = parseCronField(dow, DAY_OF_WEEK);
  if (weekdays.delete(7)) weekdays.add(0);
  return {
    minutes: sortNumbers(parseCronField(minute, MINUTE)),
    hours: sortNumbers(parseCronField(hour, HOUR)),
    days: parseCronField(dom, DAY_OF_MONTH),
    months: parseCronField(month, MONTH),
    weekdays,
    dayRestricted: !/^[*?]/.test(dom),
    weekdayRestricted: !/^[*?]/.test(dow),
    monthRestricted: !/^[*?]/.test(month),
  };
}

export function splitCronExpressions(value: string): string[] {
  return value
    .split(/[;\n]/)
    .map((part) => part.trim().split(/\s+/).join(" "))
    .filter(Boolean);
}

/** `year`, `month` (1-12), `day` of a local calendar date. */
export function cronMatchesDate(
  spec: CronSpec,
  year: number,
  month: number,
  day: number,
): boolean {
  if (!spec.months.has(month)) return false;
  const dom = spec.days.has(day);
  const dow = spec.weekdays.has(
    new Date(Date.UTC(year, month - 1, day)).getUTCDay(),
  );
  return spec.dayRestricted && spec.weekdayRestricted ? dom || dow : dom && dow;
}

/** Whether a spec matches any date within the search window from today. */
function matchesSomeDate(spec: CronSpec): boolean {
  const today = new Date();
  for (let offset = 0; offset < SEARCH_DAYS; offset += 1) {
    const day = new Date(
      Date.UTC(
        today.getUTCFullYear(),
        today.getUTCMonth(),
        today.getUTCDate() + offset,
      ),
    );
    if (
      cronMatchesDate(
        spec,
        day.getUTCFullYear(),
        day.getUTCMonth() + 1,
        day.getUTCDate(),
      )
    )
      return true;
  }
  return false;
}

/** Why one expression of a list is invalid, or null. */
function expressionError(part: string, several: boolean): string | null {
  let spec: CronSpec;
  try {
    spec = parseCron(part);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    return several ? `“${part}”: ${message}` : message;
  }
  return matchesSomeDate(spec) ? null : `“${part}” never matches a date.`;
}

/** Return a user-facing error for an invalid expression list, or null. */
export function validateCronExpression(value: string): string | null {
  if (!value.trim()) return "Enter a cron expression.";
  if (value.length > MAX_CRON_LENGTH)
    return `Use ${String(MAX_CRON_LENGTH)} characters or fewer.`;
  const parts = splitCronExpressions(value);
  if (parts.length > MAX_CRON_EXPRESSIONS)
    return `Use at most ${String(MAX_CRON_EXPRESSIONS)} expressions.`;
  for (const part of parts) {
    const error = expressionError(part, parts.length > 1);
    if (error) return error;
  }
  return null;
}

export type ZonedParts = Record<
  "year" | "month" | "day" | "hour" | "minute",
  number
>;

const zoneFormatters = new Map<string, Intl.DateTimeFormat>();

function zoneFormatter(
  timezone: string,
): ((instant: Date) => ZonedParts) | null {
  let formatter = zoneFormatters.get(timezone);
  if (!formatter) {
    try {
      formatter = new Intl.DateTimeFormat("en-US", {
        timeZone: timezone,
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "numeric",
        minute: "numeric",
        hourCycle: "h23",
      });
    } catch {
      return null;
    }
    zoneFormatters.set(timezone, formatter);
  }
  const zoned = formatter;
  return (instant) => {
    const parts = new Map(
      zoned
        .formatToParts(instant)
        .map((part) => [part.type, Number(part.value)]),
    );
    const part = (type: keyof ZonedParts): number => parts.get(type) ?? NaN;
    return {
      year: part("year"),
      month: part("month"),
      day: part("day"),
      hour: part("hour"),
      minute: part("minute"),
    };
  };
}

/** Wall-clock date and time of an instant in an IANA zone; null for an unknown zone. */
export function zonedParts(instant: Date, timezone: string): ZonedParts | null {
  return zoneFormatter(timezone)?.(instant) ?? null;
}

/**
 * Upcoming occurrences strictly after `now`. Candidate UTC instants are derived
 * from the zone's actual offsets around each matching date, then round-tripped
 * through Intl; spring-forward gaps are skipped and a fall-back fold runs once.
 */
export function nextCronOccurrences(
  expression: string,
  timezone: string,
  now = new Date(),
  count = 1,
): Date[] {
  return collectCronOccurrences(
    { expression, timezone },
    { after: now, count, untilMs: Number.POSITIVE_INFINITY },
  );
}

/** A half-open time range `[start, end)`. */
export interface CronRange {
  start: Date;
  end: Date;
}

/** Occurrences in `[start, end)`, capped at `limit`, with the same zone rules. */
export function cronOccurrencesBetween(
  expression: string,
  timezone: string,
  { start, end }: CronRange,
  limit = 5000,
): Date[] {
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return [];
  return collectCronOccurrences(
    { expression, timezone },
    {
      after: new Date(start.getTime() - 1),
      count: limit,
      untilMs: end.getTime(),
    },
  );
}

// No IANA zone is further than 14 h from UTC; one extra hour of slack.
const MAX_ZONE_OFFSET_MS = 15 * 3_600_000;

interface CronSchedule {
  expression: string;
  timezone: string;
}

/** Which occurrences to collect: after an instant, before `untilMs`, at most `count`. */
interface OccurrenceWindow {
  after: Date;
  count: number;
  untilMs: number;
}

/** A local calendar date with its UTC midnight. */
interface LocalDay {
  year: number;
  month: number;
  day: number;
  midnightMs: number;
}

function parsedSpecs(expression: string): CronSpec[] {
  try {
    return splitCronExpressions(expression).map(parseCron);
  } catch {
    return [];
  }
}

/** Wall-clock minutes of the day at which any spec runs on a date, sorted. */
export function cronWallTimes(
  specs: readonly CronSpec[],
  date: Pick<LocalDay, "year" | "month" | "day">,
): number[] {
  const wallTimes = new Set<number>();
  for (const spec of specs) {
    if (!cronMatchesDate(spec, date.year, date.month, date.day)) continue;
    for (const hour of spec.hours)
      for (const minute of spec.minutes) wallTimes.add(hour * 60 + minute);
  }
  return sortNumbers(wallTimes);
}

/** Collects occurrences of parsed specs in one zone, day by day. */
class OccurrenceCollector {
  private readonly afterMs: number;
  private readonly results: Date[] = [];

  constructor(
    private readonly specs: readonly CronSpec[],
    private readonly localParts: (instant: Date) => ZonedParts,
    private readonly window: OccurrenceWindow,
  ) {
    this.afterMs = window.after.getTime();
  }

  collect(): Date[] {
    const nowLocal = this.localParts(this.window.after);
    for (
      let offset = 0;
      offset < SEARCH_DAYS && this.results.length < this.window.count;
      offset += 1
    ) {
      const date = new Date(
        Date.UTC(nowLocal.year, nowLocal.month - 1, nowLocal.day + offset),
      );
      if (date.getTime() - MAX_ZONE_OFFSET_MS >= this.window.untilMs) break;
      this.collectDay({
        year: date.getUTCFullYear(),
        month: date.getUTCMonth() + 1,
        day: date.getUTCDate(),
        midnightMs: date.getTime(),
      });
    }
    return this.results.slice(0, this.window.count);
  }

  private collectDay(date: LocalDay): void {
    const wallTimes = cronWallTimes(this.specs, date);
    if (!wallTimes.length) return;
    const offsets = this.zoneOffsetsAround(date.midnightMs);
    const dayResults: number[] = [];
    for (const wall of wallTimes) {
      const first = this.firstInstant(date, wall, offsets);
      if (first === undefined) continue;
      dayResults.push(first);
      if (this.results.length + dayResults.length >= this.window.count) break;
    }
    this.results.push(
      ...dayResults.sort((a, b) => a - b).map((ms) => new Date(ms)),
    );
  }

  /**
   * IANA offsets can change close to the target date. Sample a wide UTC
   * window around the day, including both sides of nearby transitions.
   */
  private zoneOffsetsAround(midnightMs: number): Set<number> {
    const offsets = new Set<number>();
    for (
      let deltaMinutes = -36 * 60;
      deltaMinutes <= 60 * 60;
      deltaMinutes += 30
    ) {
      const sampleMs = midnightMs + deltaMinutes * 60_000;
      const sample = this.localParts(new Date(sampleMs));
      offsets.add(
        Date.UTC(
          sample.year,
          sample.month - 1,
          sample.day,
          sample.hour,
          sample.minute,
        ) - sampleMs,
      );
    }
    return offsets;
  }

  /**
   * The instant a wall-clock time of a date runs at, if it falls in the
   * window. An ambiguous fall-back time has two matches; only the first
   * (fold=0) runs. If it has passed, skip rather than run in the repeated hour.
   */
  private firstInstant(
    date: LocalDay,
    wall: number,
    offsets: ReadonlySet<number>,
  ): number | undefined {
    const wallMs = date.midnightMs + wall * 60_000;
    const candidates = [...offsets].map((offsetMs) => wallMs - offsetMs);
    if (candidates.every((candidateMs) => candidateMs <= this.afterMs))
      return undefined;
    const first = candidates
      .filter((candidateMs) => this.runsAt(candidateMs, date, wall))
      .sort((a, b) => a - b)[0];
    return first !== undefined &&
      first > this.afterMs &&
      first < this.window.untilMs
      ? first
      : undefined;
  }

  /** Whether an instant shows the date and wall-clock time in the zone. */
  private runsAt(instantMs: number, date: LocalDay, wall: number): boolean {
    const actual = this.localParts(new Date(instantMs));
    return (
      actual.year === date.year &&
      actual.month === date.month &&
      actual.day === date.day &&
      actual.hour * 60 + actual.minute === wall
    );
  }
}

function collectCronOccurrences(
  schedule: CronSchedule,
  window: OccurrenceWindow,
): Date[] {
  const localParts = zoneFormatter(schedule.timezone);
  if (!localParts || Number.isNaN(window.after.getTime()) || window.count < 1)
    return [];
  const specs = parsedSpecs(schedule.expression);
  if (!specs.length) return [];
  return new OccurrenceCollector(specs, localParts, window).collect();
}

// ---------------------------------------------------------------------------
// Human-readable summaries
// ---------------------------------------------------------------------------

const SHORT_DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const SHORT_MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];
const pad = (value: number): string => String(value).padStart(2, "0");
export const formatClock = (hour: number, minute: number): string =>
  `${pad(hour)}:${pad(minute)}`;

/** Label for cron weekdays (0 = Sunday), e.g. "Daily", "Weekdays", "Mon, Wed". */
export function describeCronWeekdays(days: Iterable<number>): string {
  const set = new Set(days);
  if (set.size === 7) return "Daily";
  if (set.size === 5 && [1, 2, 3, 4, 5].every((day) => set.has(day)))
    return "Weekdays";
  if (set.size === 2 && set.has(0) && set.has(6)) return "Weekends";
  return [1, 2, 3, 4, 5, 6, 0]
    .filter((day) => set.has(day))
    .map((day) => SHORT_DAYS[day])
    .join(", ");
}

function arithmeticStep(values: readonly number[]): number | null {
  const pairs = consecutivePairs(values);
  const [firstPair] = pairs;
  if (!firstPair) return null;
  const step = firstPair[1] - firstPair[0];
  return pairs.every(([previous, value]) => value - previous === step)
    ? step
    : null;
}

/** A single minute past several hours, e.g. "Every 2 h at :30, 08:30–16:30". */
function describeHourly(hours: readonly number[], minute: number): string {
  const at = minute ? ` at :${pad(minute)}` : "";
  if (hours.length === 24) return `Every hour${at}`;
  const hourStep = arithmeticStep(hours);
  if (!hourStep)
    return `At :${pad(minute)} past ${hours.map(String).join(", ")}`;
  const [firstHour, lastHour] = firstAndLast(hours);
  const spansDay = firstHour < hourStep && lastHour + hourStep > 23;
  const span = spansDay
    ? ""
    : `, ${formatClock(firstHour, minute)}–${formatClock(lastHour, minute)}`;
  return `Every ${hourStep === 1 ? "hour" : `${String(hourStep)} h`}${at}${span}`;
}

/** Several minutes of the hour, e.g. "Every 15 min" or "At :05, :35". */
function describeMinutes(minutes: readonly number[]): string {
  if (minutes.length === 60) return "Every minute";
  const minuteStep = arithmeticStep(minutes);
  const [firstMinute, lastMinute] = firstAndLast(minutes);
  return minuteStep && firstMinute < minuteStep && lastMinute + minuteStep >= 60
    ? `Every ${String(minuteStep)} min`
    : `At :${minutes.map(pad).join(", :")}`;
}

function describeTimes(spec: CronSpec): string {
  const { minutes, hours } = spec;
  if (minutes.length * hours.length <= 4) {
    return hours
      .flatMap((hour) => minutes.map((minute) => formatClock(hour, minute)))
      .join(", ");
  }
  const [minute] = minutes;
  if (minutes.length === 1 && minute !== undefined)
    return describeHourly(hours, minute);
  const everyMinutes = describeMinutes(minutes);
  if (hours.length === 24) return everyMinutes;
  const [firstHour, lastHour] = firstAndLast(hours);
  const range =
    arithmeticStep(hours) === 1
      ? `${formatClock(firstHour, 0)}–${formatClock(lastHour, 59)}`
      : `hours ${hours.join(", ")}`;
  return `${everyMinutes}, ${range}`;
}

function describeDays(spec: CronSpec): string {
  const parts: string[] = [];
  const days = sortNumbers(spec.days);
  const dayList = `day ${days.join(", ")}`;
  if (spec.dayRestricted && spec.weekdayRestricted) {
    parts.push(`${describeCronWeekdays(spec.weekdays)} or ${dayList} of month`);
  } else if (spec.dayRestricted) {
    parts.push(`${capitalize(dayList)} of month`);
  } else {
    parts.push(describeCronWeekdays(spec.weekdays));
  }
  if (spec.monthRestricted) {
    parts.push(
      `in ${sortNumbers(spec.months)
        .map((month) => SHORT_MONTHS[month - 1])
        .join(", ")}`,
    );
  }
  return parts.join(" ");
}

/** Short description like "Weekdays · Every 15 min, 08:00–17:59". */
export function describeCron(expression: string): string {
  try {
    const parts = splitCronExpressions(expression);
    if (!parts.length) return "Custom schedule";
    return parts
      .map((part) => {
        const spec = parseCron(part);
        return `${describeDays(spec)} · ${describeTimes(spec)}`;
      })
      .join("; ");
  } catch {
    return "Custom schedule";
  }
}
