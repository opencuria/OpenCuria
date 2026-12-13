/**
 * The "Schedule" section of the task editor: one segmented choice for how a
 * task repeats, the native controls of that mode, the time zone and a
 * preview of the next runs.
 */
import {
  CRON_PRESETS,
  FREQUENT_RUNS_PER_DAY,
  INTERVAL_OPTIONS,
  MAX_SCHEDULE_TIMES,
  describeScheduleWeekdays,
  maxRunsPerDay,
  nextScheduleTime,
  scheduleDraftToCron,
  scheduleDraftWithMode,
  upcomingScheduleRuns,
  type ScheduleDraft,
  type ScheduleMode,
} from "@opencuria/chat-core/scheduleDrafts";
import type {
  NativeFormRow,
  NativeFormSection,
  NativeFormTone,
} from "../ui/NativeForm.types";
import { deviceTimeZone, timeZoneGroups } from "./scheduledTaskForm";
import { formatRunClock, relativeRunTime } from "./scheduledTaskPresentation";

const MODES: {
  value: ScheduleMode;
  label: string;
  accessibilityLabel: string;
}[] = [
  { value: "once", label: "Once", accessibilityLabel: "Once" },
  { value: "times", label: "At times", accessibilityLabel: "At set times" },
  { value: "interval", label: "Interval", accessibilityLabel: "Repeating" },
  { value: "cron", label: "Cron", accessibilityLabel: "Custom cron schedule" },
];

const hourLabel = (hour: number): string =>
  `${String(hour).padStart(2, "0")}:00`;

function localDay(date: Date): string {
  return `${String(date.getFullYear())}-${String(date.getMonth())}-${String(date.getDate())}`;
}

/** "Then 14:30, Wed 09:00 and Wed 14:30" for the runs after the next one. */
function laterRuns(runs: Date[]): string {
  const labels = runs.slice(1).map((date, index) => {
    const previous = runs[index];
    return previous && localDay(date) === localDay(previous)
      ? formatRunClock(date)
      : `${new Intl.DateTimeFormat(undefined, { weekday: "short" }).format(date)} ${formatRunClock(date)}`;
  });
  const last = labels.pop();
  if (last === undefined) return "";
  return `Then ${labels.length ? `${labels.join(", ")} and ${last}` : last}.`;
}

function capitalize(text: string): string {
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}`;
}

export interface ScheduleSectionOptions {
  schedule: ScheduleDraft;
  timezone: string;
  /** Saving keeps the task paused; it will not run. */
  paused: boolean;
  /** The saved task's next run, authoritative while its schedule is unchanged. */
  nextRunAt: string | null;
  /** First problem of the schedule from the form validation. */
  error?: string | undefined;
  onSchedule: (schedule: ScheduleDraft) => void;
  onTimezone: (timezone: string) => void;
  disabled?: boolean | undefined;
  now?: Date;
}

/** What the rows of a repeat mode are built from. */
interface ModeRowContext {
  schedule: ScheduleDraft;
  set: (next: Partial<ScheduleDraft>) => void;
  disabled: boolean | undefined;
}

function weekdaysRow({
  schedule,
  set,
  disabled,
}: ModeRowContext): NativeFormRow {
  return {
    kind: "weekdays",
    id: "schedule-days",
    label: "Days",
    summary: schedule.weekdays.length
      ? describeScheduleWeekdays(schedule.weekdays)
      : "None",
    value: schedule.weekdays,
    onChange: (weekdays) => {
      set({ weekdays });
    },
    disabled,
  };
}

function onceRows({
  schedule,
  set,
  disabled,
}: ModeRowContext): NativeFormRow[] {
  return [
    {
      kind: "date",
      id: "schedule-date",
      label: "Date",
      mode: "date",
      value: schedule.date,
      onChange: (date) => {
        set({ date });
      },
      disabled,
    },
    {
      kind: "date",
      id: "schedule-time",
      label: "Time",
      mode: "time",
      value: schedule.times[0] ?? "09:00",
      onChange: (time) => {
        set({ times: [time] });
      },
      disabled,
    },
  ];
}

function timeRow(
  { schedule, set, disabled }: ModeRowContext,
  time: string,
  index: number,
): NativeFormRow {
  const { times } = schedule;
  return {
    kind: "date",
    id: `schedule-time-${String(index)}`,
    label: times.length > 1 ? `Time ${String(index + 1)}` : "Time",
    mode: "time",
    value: time,
    onChange: (value) => {
      set({
        times: times.map((entry, position) =>
          position === index ? value : entry,
        ),
      });
    },
    onRemove:
      times.length > 1
        ? () => {
            set({ times: times.filter((_, position) => position !== index) });
          }
        : undefined,
    disabled,
  };
}

function timesRows(context: ModeRowContext): NativeFormRow[] {
  const { schedule, set, disabled } = context;
  return [
    weekdaysRow(context),
    ...schedule.times.map((time, index) => timeRow(context, time, index)),
    {
      kind: "button",
      id: "schedule-add-time",
      title: "Add time",
      symbol: "plus",
      disabled:
        Boolean(disabled) || schedule.times.length >= MAX_SCHEDULE_TIMES,
      onPress: () => {
        set({ times: [...schedule.times, nextScheduleTime(schedule.times)] });
      },
    },
  ];
}

function hourPicker(
  { set, disabled }: ModeRowContext,
  row: {
    id: string;
    label: string;
    value: number;
    first: number;
    key: "window_start" | "window_end";
  },
): NativeFormRow {
  return {
    kind: "picker",
    id: row.id,
    label: row.label,
    value: String(row.value),
    groups: [
      {
        options: Array.from({ length: 24 }, (_, index) => ({
          value: String(index + row.first),
          label: hourLabel(index + row.first),
        })),
      },
    ],
    onChange: (value: string) => {
      set({ [row.key]: Number(value) });
    },
    disabled,
  };
}

function intervalRows(context: ModeRowContext): NativeFormRow[] {
  const { schedule, set, disabled } = context;
  return [
    weekdaysRow(context),
    {
      kind: "picker",
      id: "schedule-interval",
      label: "Every",
      value: schedule.interval,
      groups: [
        {
          options: INTERVAL_OPTIONS.map((option) => ({
            value: option.value,
            label: option.label,
          })),
        },
      ],
      onChange: (interval) => {
        set({ interval });
      },
      disabled,
    },
    {
      kind: "toggle",
      id: "schedule-window",
      label: "Only between",
      value: schedule.window_enabled,
      onChange: (windowEnabled) => {
        set({ window_enabled: windowEnabled });
      },
      disabled,
    },
    ...(schedule.window_enabled
      ? [
          hourPicker(context, {
            id: "schedule-window-start",
            label: "From",
            value: schedule.window_start,
            first: 0,
            key: "window_start",
          }),
          hourPicker(context, {
            id: "schedule-window-end",
            label: "Until",
            value: schedule.window_end,
            first: 1,
            key: "window_end",
          }),
        ]
      : []),
  ];
}

function cronRows({
  schedule,
  set,
  disabled,
}: ModeRowContext): NativeFormRow[] {
  const preset = CRON_PRESETS.find(
    (item) => item.expression === schedule.cron_expression.trim(),
  );
  return [
    {
      kind: "text",
      id: "schedule-cron",
      label: "Cron expression",
      placeholder: "*/30 9-17 * * 1-5",
      value: schedule.cron_expression,
      monospace: true,
      onChange: (cronExpression) => {
        set({ cron_expression: cronExpression });
      },
      disabled,
    },
    {
      kind: "picker",
      id: "schedule-cron-preset",
      label: "Preset",
      value: preset?.expression ?? "",
      groups: [
        {
          options: [
            ...(preset ? [] : [{ value: "", label: "Custom" }]),
            ...CRON_PRESETS.map((item) => ({
              value: item.expression,
              label: item.label,
            })),
          ],
        },
      ],
      onChange: (expression) => {
        if (expression) set({ cron_expression: expression });
      },
      disabled,
    },
  ];
}

const MODE_ROWS: Readonly<
  Record<ScheduleMode, (context: ModeRowContext) => NativeFormRow[]>
> = {
  once: onceRows,
  times: timesRows,
  interval: intervalRows,
  cron: cronRows,
};

/** The next run as the "Next run" row shows it. */
function nextRunValue(
  { error, paused }: Pick<ScheduleSectionOptions, "error" | "paused">,
  runs: Date[],
  now: Date,
): { text: string; tone: NativeFormTone } {
  if (error) return { text: "—", tone: "muted" };
  if (paused) return { text: "Paused", tone: "muted" };
  const [next] = runs;
  return next
    ? { text: capitalize(relativeRunTime(next, now)), tone: "accent" }
    : { text: "None", tone: "muted" };
}

/** The section's footer: the error, a frequency warning, or notes. */
function scheduleFooter(
  { schedule, timezone, paused, error }: ScheduleSectionOptions,
  runs: Date[],
  now: Date,
): { text: string; tone: NativeFormTone } {
  if (error) return { text: error, tone: "danger" };
  const perDay =
    schedule.mode === "once"
      ? 0
      : maxRunsPerDay(scheduleDraftToCron(schedule), now);
  if (perDay > FREQUENT_RUNS_PER_DAY)
    return {
      text: `Up to ${String(perDay)} runs a day. Each run starts a new chat.`,
      tone: "warning",
    };
  const zoneNote =
    timezone !== deviceTimeZone() ? `Times above are in ${timezone}.` : "";
  return {
    text: [
      schedule.mode === "cron"
        ? "Five fields: minute, hour, day, month, weekday (0 is Sunday). Separate several with “;”."
        : "",
      paused ? "" : laterRuns(runs),
      zoneNote,
    ]
      .filter(Boolean)
      .join(" "),
    tone: "muted",
  };
}

export function scheduleFormSection(
  options: ScheduleSectionOptions,
): NativeFormSection {
  const { schedule, timezone, nextRunAt, error, onSchedule, disabled } =
    options;
  const now = options.now ?? new Date();
  const set = (next: Partial<ScheduleDraft>) => {
    onSchedule({ ...schedule, ...next });
  };
  const runs = error
    ? []
    : upcomingScheduleRuns(schedule, timezone, { now, nextRunAt });
  const next = nextRunValue(options, runs, now);
  const footer = scheduleFooter(options, runs, now);
  return {
    id: "schedule",
    title: "Schedule",
    rows: [
      {
        kind: "segmented",
        id: "schedule-mode",
        label: "Repeat",
        value: schedule.mode,
        options: MODES,
        onChange: (mode) => {
          onSchedule(
            scheduleDraftWithMode(
              schedule,
              mode as ScheduleMode,
              timezone,
              now,
            ),
          );
        },
        disabled,
      },
      ...MODE_ROWS[schedule.mode]({ schedule, set, disabled }),
      {
        kind: "picker",
        id: "schedule-timezone",
        label: "Time zone",
        value: timezone,
        groups: timeZoneGroups(timezone).map((group) => ({
          title: group.title,
          options: group.zones.map((zone) => ({ value: zone, label: zone })),
        })),
        onChange: options.onTimezone,
        disabled,
      },
      {
        kind: "value",
        id: "schedule-next-run",
        label: "Next run",
        value: next.text,
        tone: next.tone,
      },
    ],
    footer: footer.text || undefined,
    footerTone: footer.tone,
  };
}
