mod tokens;

use std::{collections::HashMap, ops::Range};

use serde_json::{json, Value};
use tokens::{DateToken, Text, TimeToken, Token};

const LAST_DAY: i64 = 3_652_059; // datetime.date.max.toordinal()
const DAY_MINUTES: i64 = 24 * 60;

#[derive(Clone, Copy)]
pub struct Now {
    day: i64,
    year: i64,
    minute: i64,
}

impl Now {
    pub fn new(day: i64, year: i64, minute: i64) -> Option<Self> {
        let first = ordinal(year, 1, 1)?;
        let last = ordinal(year, 12, 31)?;
        ((first..=last).contains(&day) && (0..DAY_MINUTES).contains(&minute)).then_some(Self {
            day,
            year,
            minute,
        })
    }

    fn timestamp(self) -> i64 {
        self.day * DAY_MINUTES + self.minute
    }
}

fn ordinal(year: i64, month: i64, day: i64) -> Option<i64> {
    if !(1..=9999).contains(&year) || !(1..=12).contains(&month) {
        return None;
    }
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let month_lengths = [
        31,
        if leap { 29 } else { 28 },
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    let month = (month - 1) as usize;
    if !(1..=month_lengths[month]).contains(&day) {
        return None;
    }
    let previous_year = year - 1;
    let year_start =
        365 * previous_year + previous_year / 4 - previous_year / 100 + previous_year / 400;
    Some(year_start + month_lengths[..month].iter().sum::<i64>() + day)
}

fn resolve_day(token: DateToken, now: Now) -> Result<Option<(i64, bool)>, DateOverflow> {
    let resolved = match token {
        DateToken::Relative(offset) => (now.day + offset, false),
        DateToken::Weekday { day, next_week } => {
            let weekday = (now.day - 1) % 7;
            let delta = if next_week {
                7 + day - weekday
            } else {
                (day - weekday).rem_euclid(7)
            };
            (now.day + delta, delta == 0)
        }
        DateToken::YearMonthDay(year, month, day) => {
            return Ok(ordinal(year, month, day).map(|day| (day, false)));
        }
        DateToken::MonthDay(month, day) => {
            let next = (now.year..now.year + 8)
                .filter_map(|year| ordinal(year, month, day))
                .find(|&day| day >= now.day);
            return Ok(next.map(|day| (day, false)));
        }
    };
    checked_stamp(resolved.0 * DAY_MINUTES)?;
    Ok(Some(resolved))
}

struct DateOverflow;

fn checked_stamp(stamp: i64) -> Result<i64, DateOverflow> {
    (DAY_MINUTES..(LAST_DAY + 1) * DAY_MINUTES)
        .contains(&stamp)
        .then_some(stamp)
        .ok_or(DateOverflow)
}

struct Draft {
    kind: &'static str,
    title: String,
    start: Option<i64>,
    end: Option<i64>,
    period: Option<&'static str>,
    duration: Option<i64>,
    flags: Vec<&'static str>,
}

impl Draft {
    fn new(kind: &'static str, title: String) -> Self {
        Self {
            kind,
            title,
            start: None,
            end: None,
            period: (kind == "TASK").then_some("daily"),
            duration: None,
            flags: Vec::new(),
        }
    }

    fn invalid_date(title: &str) -> Self {
        let mut draft = Self::new("TASK", title.to_owned());
        draft.flags.push("invalid_date");
        draft
    }

    fn into_json(self) -> Value {
        json!((
            self.kind,
            self.title,
            self.start,
            self.end,
            self.period,
            self.duration,
            self.flags
        ))
    }
}

fn title_or_source(text: &Text, spans: Vec<Range<usize>>) -> String {
    let title = text.title_without(spans);
    if title.is_empty() {
        text.source.to_owned()
    } else {
        title
    }
}

fn plan(
    text: &Text,
    date_span: Range<usize>,
    mut day: i64,
    check_time: bool,
    time: Token<TimeToken>,
    now: Now,
) -> Result<Draft, DateOverflow> {
    let mut start = day * DAY_MINUTES + time.value.minute;
    if check_time && start <= now.timestamp() {
        day += 7;
        start = checked_stamp(day * DAY_MINUTES + time.value.minute)?;
    }

    let mut spans = vec![date_span, time.span];
    let end = if let Some(minute) = time.value.end_minute {
        day * DAY_MINUTES + minute
    } else if let Some(duration) = text.duration() {
        spans.push(duration.span);
        start + duration.value
    } else {
        start + 60
    };
    let end = checked_stamp(if end <= start { end + DAY_MINUTES } else { end })?;
    let mut draft = Draft::new("PLAN", title_or_source(text, spans));
    draft.start = Some(start);
    draft.end = Some(end);
    if time.value.ambiguous {
        draft.flags.push("ampm");
    }
    if start <= now.timestamp() {
        draft.flags.push("past_time");
    }
    Ok(draft)
}

fn classify(text: &Text, now: Now) -> Result<Draft, DateOverflow> {
    if let Some(recurrence) = text.recurring() {
        let title = text.title_without(vec![recurrence.span]);
        let remainder = Text {
            source: &title,
            classes: text.classes,
        };
        let has_time = remainder.time().is_some() || remainder.relative_duration().is_some();
        let mut draft = Draft::new(
            "RECURRING",
            if title.is_empty() {
                text.source.to_owned()
            } else {
                title
            },
        );
        draft.period = Some(recurrence.value);
        if has_time {
            draft.flags.push("recurring_time_kept_in_title");
        }
        return Ok(draft);
    }
    if let Some(duration) = text.relative_duration() {
        let mut draft = Draft::new("TIMER", title_or_source(text, vec![duration.span]));
        draft.duration = Some(duration.value);
        return Ok(draft);
    }

    let date = if let Some(token) = text.date() {
        resolve_day(token.value, now)?.map(|(day, check)| (token.span, day, check))
    } else {
        None
    };
    match (date, text.time()) {
        (Some((span, day, check)), Some(time)) => plan(text, span, day, check, time, now),
        (Some((span, day, _)), None) => {
            let mut draft = Draft::new("NOTE", title_or_source(text, vec![span]));
            draft.start = Some(day * DAY_MINUTES);
            Ok(draft)
        }
        (None, Some(time)) => {
            let mut draft = Draft::new("ALARM", title_or_source(text, vec![time.span]));
            let start = now.day * DAY_MINUTES + time.value.minute;
            draft.start = Some(checked_stamp(if start <= now.timestamp() {
                start + DAY_MINUTES
            } else {
                start
            })?);
            draft.flags.push("alarm_or_plan");
            if time.value.ambiguous {
                draft.flags.push("ampm");
            }
            Ok(draft)
        }
        (None, None) => Ok(Draft::new("TASK", text.source.to_owned())),
    }
}

pub fn parse(source: &str, classes: &HashMap<char, u8>, now: Now) -> Value {
    let original = Text { source, classes };
    let text = Text {
        source: original.trim(),
        classes,
    };
    if text.source.is_empty() {
        return Draft::new("TASK", source.to_owned()).into_json();
    }
    if text.invalid_explicit_date(|token| matches!(resolve_day(token, now), Ok(Some(_)))) {
        return Draft::invalid_date(text.source).into_json();
    }
    classify(&text, now)
        .unwrap_or_else(|_| Draft::invalid_date(text.source))
        .into_json()
}
