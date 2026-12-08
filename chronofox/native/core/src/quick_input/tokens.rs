use std::{collections::HashMap, ops::Range};

pub(super) struct Token<T> {
    pub span: Range<usize>,
    pub value: T,
}

pub(super) enum DateToken {
    Relative(i64),
    Weekday { day: i64, next_week: bool },
    YearMonthDay(i64, i64, i64),
    MonthDay(i64, i64),
}

pub(super) struct TimeToken {
    pub minute: i64,
    pub end_minute: Option<i64>,
    pub ambiguous: bool,
}

struct ClockTime {
    hour: i64,
    modifier: Option<&'static str>,
    minute: i64,
}

const MODIFIERS: &[&str] = &["오전", "아침", "오후", "저녁", "밤", "낮"];
const HOURS: &[&str] = &[
    "열두", "열한", "다섯", "여섯", "일곱", "여덟", "아홉", "한", "두", "세", "네", "열",
];
const HOUR_VALUES: &[i64] = &[12, 11, 5, 6, 7, 8, 9, 1, 2, 3, 4, 10];
const WEEKDAYS: &[&str] = &[
    "월요일",
    "화요일",
    "수요일",
    "목요일",
    "금요일",
    "토요일",
    "일요일",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
    "mon",
    "tue",
    "wed",
    "thu",
    "fri",
    "sat",
    "sun",
];
const PARTICLES: &[&str] = &[
    "에는", "에서", "에", "엔", "은", "는", "까지", "부터", "이", "도",
];

pub(super) struct Text<'a> {
    pub source: &'a str,
    pub classes: &'a HashMap<char, u8>,
}

impl Text<'_> {
    fn at(&self, position: usize) -> Option<char> {
        self.source[position..].chars().next()
    }

    fn before(&self, position: usize) -> Option<char> {
        self.source[..position].chars().next_back()
    }

    fn digit(&self, value: char) -> Option<i64> {
        value
            .to_digit(10)
            .or_else(|| {
                self.classes
                    .get(&value)
                    .copied()
                    .filter(|&class| class < 10)
                    .map(u32::from)
            })
            .map(i64::from)
    }

    fn is_word(&self, value: char) -> bool {
        value.is_ascii_alphanumeric()
            || value == '_'
            || is_hangul(value)
            || self.classes.get(&value).is_some_and(|&class| class <= 10)
    }

    fn is_space(&self, value: char) -> bool {
        matches!(value, '\t'..='\r' | '\x1c'..=' ') || self.classes.get(&value) == Some(&11)
    }

    pub fn trim(&self) -> &str {
        self.source.trim_matches(|value| self.is_space(value))
    }

    fn skip_space(&self, position: usize) -> usize {
        self.source.len()
            - self.source[position..]
                .trim_start_matches(|value| self.is_space(value))
                .len()
    }

    fn require_space(&self, position: usize) -> Option<usize> {
        let end = self.skip_space(position);
        (end > position).then_some(end)
    }

    fn prefix(&self, position: usize, literal: &str) -> Option<usize> {
        let end = position + literal.len();
        self.source
            .get(position..end)
            .filter(|part| part.eq_ignore_ascii_case(literal))
            .map(|_| end)
    }

    fn one_of<'a>(&self, position: usize, literals: &'a [&str]) -> Option<(&'a str, usize)> {
        literals
            .iter()
            .find_map(|&literal| self.prefix(position, literal).map(|end| (literal, end)))
    }

    fn word_start(&self, position: usize) -> bool {
        !self
            .before(position)
            .is_some_and(|value| self.is_word(value))
    }

    fn word_end(&self, position: usize) -> bool {
        !self.at(position).is_some_and(|value| self.is_word(value))
    }

    fn follows_digit(&self, position: usize) -> bool {
        self.before(position)
            .and_then(|value| self.digit(value))
            .is_some()
    }

    fn number(&self, start: usize, max: usize) -> Option<(i64, usize)> {
        let mut value = 0;
        let mut end = start;
        for character in self.source[start..].chars().take(max) {
            let Some(digit) = self.digit(character) else {
                break;
            };
            value = value * 10 + digit;
            end += character.len_utf8();
        }
        (start != end).then_some((value, end))
    }

    fn matches<'a, T: 'a>(
        &'a self,
        matcher: impl Fn(usize) -> Option<(T, usize)> + 'a,
    ) -> impl Iterator<Item = Token<T>> + 'a {
        let mut end = 0;
        std::iter::from_fn(move || {
            while let Some(character) = self.at(end) {
                let start = end;
                if let Some((value, matched_end)) = matcher(start) {
                    end = matched_end;
                    return Some(Token {
                        span: start..end,
                        value,
                    });
                }
                // For patterns with leading space, only the first start in a run can win.
                end = start + character.len_utf8();
                if self.is_space(character) {
                    end = self.skip_space(end);
                }
            }
            None
        })
    }

    pub fn recurring(&self) -> Option<Token<&'static str>> {
        self.matches(|start| {
            if let Some((phrase, end)) =
                self.one_of(start, &["매일", "매주", "매달", "매월", "매년"])
            {
                return Some((
                    match phrase {
                        "매일" => "daily",
                        "매주" => "weekly",
                        "매년" => "yearly",
                        _ => "monthly",
                    },
                    end,
                ));
            }
            let unit = self.require_space(self.prefix(start, "every")?)?;
            let (word, end) = self.one_of(unit, &["day", "week", "month", "year"])?;
            Some((
                match word {
                    "day" => "daily",
                    "week" => "weekly",
                    "month" => "monthly",
                    _ => "yearly",
                },
                end,
            ))
        })
        .next()
    }

    fn korean_duration(&self, start: usize) -> Option<(i64, usize)> {
        let (amount, end) = self.number(start, 3)?;
        let (unit, end) = self.one_of(self.skip_space(end), &["분", "시간"])?;
        Some((
            if unit == "분" { amount } else { amount * 60 },
            self.skip_space(end),
        ))
    }

    pub fn relative_duration(&self) -> Option<Token<i64>> {
        self.matches(|start| {
            if let Some((minutes, suffix)) = self.korean_duration(start) {
                if let Some((_, end)) = self.one_of(suffix, &["뒤", "후"]) {
                    return Some((minutes, end));
                }
            }
            if !self.word_start(start) {
                return None;
            }
            let quantity = self.require_space(self.prefix(start, "in")?)?;
            let (amount, end) = self.number(quantity, 3)?;
            let (unit, end) = self.one_of(
                self.skip_space(end),
                &[
                    "minutes", "minute", "mins", "min", "hours", "hour", "hrs", "hr",
                ],
            )?;
            self.word_end(end).then_some((
                if unit.starts_with('h') {
                    amount * 60
                } else {
                    amount
                },
                end,
            ))
        })
        .next()
    }

    pub fn duration(&self) -> Option<Token<i64>> {
        self.matches(|start| {
            let (minutes, suffix) = self.korean_duration(start)?;
            Some((minutes, self.prefix(suffix, "동안")?))
        })
        .next()
    }

    fn relative_day(&self, start: usize) -> Option<(DateToken, usize)> {
        let (word, end) = self.one_of(
            start,
            &["오늘", "내일", "모레", "글피", "today", "tomorrow"],
        )?;
        if word.is_ascii() && !(self.word_start(start) && self.word_end(end)) {
            return None;
        }
        let offset = match word {
            "오늘" | "today" => 0,
            "내일" | "tomorrow" => 1,
            "모레" => 2,
            _ => 3,
        };
        Some((DateToken::Relative(offset), end))
    }

    fn relative_days(&self, start: usize) -> Option<(DateToken, usize)> {
        let (days, end) = self.number(start, 3)?;
        let suffix = self.skip_space(self.prefix(end, "일")?);
        let (_, end) = self.one_of(suffix, &["뒤", "후"])?;
        Some((DateToken::Relative(days), end))
    }

    fn next_week(&self, start: usize) -> Option<usize> {
        if let Some(end) = self.prefix(start, "다음") {
            return Some(self.skip_space(self.prefix(self.skip_space(end), "주")?));
        }
        let week = self.require_space(self.prefix(start, "next")?)?;
        self.require_space(self.prefix(week, "week")?)
    }

    fn weekday_at(&self, start: usize, next_week: bool) -> Option<(DateToken, usize)> {
        for (index, &word) in WEEKDAYS.iter().enumerate() {
            let Some(end) = self.prefix(start, word) else {
                continue;
            };
            let end = if index < 7 {
                let end = self.one_of(end, PARTICLES).map_or(end, |(_, end)| end);
                if self.at(end).is_some_and(is_hangul) {
                    continue;
                }
                end
            } else {
                if !(self.word_start(start) && self.word_end(end)) {
                    continue;
                }
                end
            };
            return Some((
                DateToken::Weekday {
                    day: (index % 7) as i64,
                    next_week,
                },
                end,
            ));
        }
        None
    }

    fn weekday(&self, start: usize) -> Option<(DateToken, usize)> {
        if let Some(weekday) = self
            .next_week(start)
            .and_then(|end| self.weekday_at(end, true))
        {
            return Some(weekday);
        }
        if self.before(start).is_some_and(is_hangul) {
            return None;
        }
        self.weekday_at(start, false)
    }

    fn year_month_day(&self, start: usize) -> Option<(DateToken, usize)> {
        let mut year = 0;
        let mut end = start;
        for _ in 0..4 {
            let (digit, next) = self.number(end, 1)?;
            year = year * 10 + digit;
            end = next;
        }
        let (month, end) = self.number(self.prefix(end, "-")?, 2)?;
        let (day, end) = self.number(self.prefix(end, "-")?, 2)?;
        Some((DateToken::YearMonthDay(year, month, day), end))
    }

    fn korean_month_day(&self, start: usize) -> Option<(DateToken, usize)> {
        let (month, end) = self.number(start, 2)?;
        let (day, end) = self.number(self.skip_space(self.prefix(end, "월")?), 2)?;
        Some((DateToken::MonthDay(month, day), self.prefix(end, "일")?))
    }

    fn slash_month_day(&self, start: usize) -> Option<(DateToken, usize)> {
        if self.follows_digit(start) {
            return None;
        }
        let (month, end) = self.number(start, 2)?;
        let (day, end) = self.number(self.prefix(end, "/")?, 2)?;
        self.at(end)
            .and_then(|value| self.digit(value))
            .is_none()
            .then_some((DateToken::MonthDay(month, day), end))
    }

    pub fn date(&self) -> Option<Token<DateToken>> {
        self.matches(|start| self.relative_day(start))
            .next()
            .or_else(|| self.matches(|start| self.relative_days(start)).next())
            .or_else(|| self.matches(|start| self.weekday(start)).next())
            .or_else(|| self.matches(|start| self.year_month_day(start)).next())
            .or_else(|| self.matches(|start| self.korean_month_day(start)).next())
            .or_else(|| self.matches(|start| self.slash_month_day(start)).next())
    }

    pub fn invalid_explicit_date(&self, valid: impl Fn(DateToken) -> bool) -> bool {
        self.matches(|start| self.year_month_day(start))
            .any(|token| !valid(token.value))
            || self
                .matches(|start| self.korean_month_day(start))
                .any(|token| !valid(token.value))
            || self
                .matches(|start| self.slash_month_day(start))
                .any(|token| {
                    matches!(token.value, DateToken::MonthDay(1..=12, _)) && !valid(token.value)
                })
    }

    fn time_prefix(&self, start: usize) -> Option<(Option<&'static str>, usize)> {
        let modifier = self.one_of(start, MODIFIERS);
        let number = self.skip_space(modifier.map_or(start, |(_, end)| end));
        (!self.follows_digit(number)).then_some((modifier.map(|(value, _)| value), number))
    }

    fn hour(&self, start: usize) -> Option<(i64, usize)> {
        if let Some((word, end)) = self.one_of(start, HOURS) {
            let index = HOURS.iter().position(|&hour| hour == word)?;
            return Some((HOUR_VALUES[index], end));
        }
        self.number(start, 2)
    }

    fn minute(&self, start: usize) -> (i64, usize) {
        if let Some(end) = self.prefix(start, "반") {
            return (30, end);
        }
        let Some((first, end)) = self.number(start, 1) else {
            return (0, start);
        };
        let (value, end) = if matches!(self.at(start), Some('0'..='5')) {
            self.number(end, 1)
                .map_or((first, end), |(next, end)| (first * 10 + next, end))
        } else {
            (first, end)
        };
        self.prefix(end, "분")
            .map_or((0, start), |end| (value, end))
    }

    fn clock_hour_end(&self, position: usize) -> Option<usize> {
        let end = self.prefix(position, "시")?;
        self.prefix(end, "간").is_none().then_some(end)
    }

    fn range_time(&self, start: usize) -> Option<((ClockTime, ClockTime), usize)> {
        let (first_mod, first_start) = self.time_prefix(start)?;
        let (hour, end) = self.hour(first_start)?;
        self.range_after_hour(hour, first_mod, end).or_else(|| {
            // With the first 시 omitted, "23분~3시" can split into hour 2 and minute 3.
            let (short_hour, short_end) = self.number(first_start, 1)?;
            if short_end == end {
                return None;
            }
            self.range_after_hour(short_hour, first_mod, short_end)
        })
    }

    fn range_after_hour(
        &self,
        first: i64,
        first_mod: Option<&'static str>,
        first_end: usize,
    ) -> Option<((ClockTime, ClockTime), usize)> {
        let optional_hour = self.skip_space(first_end);
        let minute_start =
            self.skip_space(self.prefix(optional_hour, "시").unwrap_or(optional_hour));
        let (first_minute, separator) = self.minute(minute_start);
        let (_, end) = self.one_of(self.skip_space(separator), &["~", "-"])?;
        let (second_mod, second_start) = self.time_prefix(self.skip_space(end))?;
        let (second, second_end) = self.hour(second_start)?;
        let (second_minute, end) = self.minute(self.skip_space(self.clock_hour_end(second_end)?));
        Some((
            (
                ClockTime {
                    hour: first,
                    modifier: first_mod,
                    minute: first_minute,
                },
                ClockTime {
                    hour: second,
                    modifier: second_mod,
                    minute: second_minute,
                },
            ),
            end,
        ))
    }

    fn korean_time(&self, start: usize) -> Option<(ClockTime, usize)> {
        let (modifier, start) = self.time_prefix(start)?;
        let (hour, end) = self.hour(start)?;
        let (minute, end) = self.minute(self.skip_space(self.clock_hour_end(end)?));
        Some((
            ClockTime {
                hour,
                modifier,
                minute,
            },
            end,
        ))
    }

    fn colon_time(&self, start: usize) -> Option<(ClockTime, usize)> {
        let (modifier, start) = self.time_prefix(start)?;
        let (hour, end) = self.number(start, 2)?;
        let end = self.prefix(end, ":")?;
        let first = self.at(end)?.to_digit(6)?;
        let (second, end) = self.number(end + 1, 1)?;
        let minute = i64::from(first) * 10 + second;
        self.at(end)
            .and_then(|value| self.digit(value))
            .is_none()
            .then_some((
                ClockTime {
                    hour,
                    modifier,
                    minute,
                },
                end,
            ))
    }

    fn word_time(&self, start: usize) -> Option<(TimeToken, usize)> {
        if self.before(start).is_some_and(is_hangul) {
            return None;
        }
        let (word, mut end) = self.one_of(start, &["자정", "정오"])?;
        if let Some(particle_end) = self
            .prefix(end, "에")
            .filter(|&end| !self.at(end).is_some_and(is_hangul))
        {
            end = particle_end;
        } else if self.at(end).is_some_and(is_hangul)
            && self.one_of(end, &["까지", "쯤", "부터"]).is_none()
        {
            return None;
        }
        Some((
            TimeToken {
                minute: if word == "정오" { 720 } else { 0 },
                end_minute: None,
                ambiguous: false,
            },
            end,
        ))
    }

    pub fn time(&self) -> Option<Token<TimeToken>> {
        for token in self.matches(|start| self.range_time(start)) {
            let (first, second) = token.value;
            if first.hour > 23 || second.hour > 23 {
                continue;
            }
            let (first_hour, first_ambiguous) = apply_ampm(first.hour, first.modifier);
            let (second_hour, second_ambiguous) = match (first.modifier, second.modifier) {
                (Some("오전" | "아침"), None)
                    if (1..=11).contains(&first.hour) && second.hour == 12 =>
                {
                    (12, false)
                }
                (Some("오전" | "아침"), None)
                    if (1..first.hour).contains(&second.hour) && first.hour <= 11 =>
                {
                    (second.hour + 12, false)
                }
                (first_mod, second_mod) if first_mod.or(second_mod).is_some() => {
                    apply_ampm(second.hour, second_mod.or(first_mod))
                }
                _ if first.hour >= 13 || first_hour == 0 => (second.hour, false),
                _ => apply_ampm(second.hour, None),
            };
            return Some(Token {
                span: token.span,
                value: TimeToken {
                    minute: first_hour * 60 + first.minute,
                    end_minute: Some(second_hour * 60 + second.minute),
                    ambiguous: first_ambiguous || second_ambiguous,
                },
            });
        }
        let korean = self.matches(|start| self.korean_time(start));
        let colon = self.matches(|start| self.colon_time(start));
        for token in korean.chain(colon) {
            let ClockTime {
                hour,
                modifier,
                minute,
            } = token.value;
            if hour <= 23 {
                let (hour, ambiguous) = apply_ampm(hour, modifier);
                return Some(Token {
                    span: token.span,
                    value: TimeToken {
                        minute: hour * 60 + minute,
                        end_minute: None,
                        ambiguous,
                    },
                });
            }
        }
        self.matches(|start| self.word_time(start)).next()
    }

    pub fn title_without(&self, mut spans: Vec<Range<usize>>) -> String {
        spans.sort_unstable_by_key(|span| (span.start, span.end));
        let mut joined = String::new();
        let mut cursor = 0;
        for span in spans {
            if span.start >= cursor {
                joined.push_str(&self.source[cursor..span.start]);
                cursor = span.end;
            }
        }
        joined.push_str(&self.source[cursor..]);
        joined
            .split(|value| self.is_space(value))
            .filter(|word| !word.is_empty())
            .collect::<Vec<_>>()
            .join(" ")
    }
}

fn is_hangul(value: char) -> bool {
    matches!(value, '가'..='힣')
}

fn apply_ampm(hour: i64, modifier: Option<&str>) -> (i64, bool) {
    match modifier {
        Some("오전" | "밤") if hour == 12 => (0, false),
        Some("오후" | "저녁" | "밤" | "낮") if (1..=11).contains(&hour) => (hour + 12, false),
        None if (1..=7).contains(&hour) => (hour + 12, true),
        _ => (hour, false),
    }
}
