use std::{
    cmp::Reverse,
    collections::{BinaryHeap, HashMap},
};

// Input rows are (start ordinal, end ordinal, title, ID).
pub type Plan = (u32, u32, String, String);
// Results contain (source index, sorted position, lane) for each requested day.
pub type Match = (usize, usize, usize);

pub fn layout(days: &[u32], plans: &[Plan], include_lanes: bool) -> Vec<Vec<Match>> {
    let mut ordered: Vec<_> = (0..plans.len()).collect();
    ordered.sort_by_key(|&index| {
        let (start, end, title, _) = &plans[index];
        (*start, *end, title)
    });

    let mut lanes = HashMap::new();
    if include_lanes {
        let mut occupied = BinaryHeap::<Reverse<(u32, usize)>>::new();
        let mut available = BinaryHeap::<Reverse<usize>>::new();
        let mut next_lane = 0;
        for &index in &ordered {
            let (start, end, _, id) = &plans[index];
            while let Some(&Reverse((last_day, lane))) = occupied.peek() {
                if last_day >= *start {
                    break;
                }
                occupied.pop();
                available.push(Reverse(lane));
            }
            let lane = available.pop().map_or_else(
                || {
                    let lane = next_lane;
                    next_lane += 1;
                    lane
                },
                |Reverse(lane)| lane,
            );
            occupied.push(Reverse((*end, lane)));
            lanes.insert(id, lane);
        }
    }

    let mut result = vec![Vec::new(); days.len()];
    for (position, index) in ordered.into_iter().enumerate() {
        let (start, end, _, id) = &plans[index];
        let first = days.partition_point(|day| day < start);
        let last = days.partition_point(|day| day <= end);
        let lane = lanes.get(id).copied().unwrap_or_default();
        for hits in &mut result[first..last] {
            hits.push((index, position, lane));
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::layout;

    #[test]
    fn overlaps_include_last_day_and_lowest_free_lane_is_reused() {
        let plans = [
            (2, 4, "second".into(), "b".into()),
            (1, 2, "first".into(), "a".into()),
            (3, 3, "third".into(), "c".into()),
        ];
        assert_eq!(
            layout(&[2, 3, 4], &plans, true),
            vec![
                vec![(1, 0, 0), (0, 1, 1)],
                vec![(0, 1, 1), (2, 2, 0)],
                vec![(0, 1, 1)],
            ]
        );
    }
}
