use std::collections::HashMap;

pub struct SearchIndex {
    documents: Vec<Vec<String>>,
    postings: HashMap<[u8; 3], Vec<usize>>,
}

impl SearchIndex {
    pub fn new(documents: Vec<Vec<String>>) -> Self {
        let mut postings = HashMap::<[u8; 3], Vec<usize>>::new();
        for (position, fields) in documents.iter().enumerate() {
            for field in fields {
                for trigram in field.as_bytes().windows(3) {
                    let entries = postings
                        .entry([trigram[0], trigram[1], trigram[2]])
                        .or_default();
                    if entries.last() != Some(&position) {
                        entries.push(position);
                    }
                }
            }
        }
        Self {
            documents,
            postings,
        }
    }

    pub fn find(&self, query: &str) -> Vec<usize> {
        if query.is_empty() {
            return Vec::new();
        }
        let matches = |position: &usize| {
            self.documents[*position]
                .iter()
                .any(|field| field.contains(query))
        };
        let mut smallest = None::<&Vec<usize>>;
        for trigram in query.as_bytes().windows(3) {
            let Some(posting) = self.postings.get(&[trigram[0], trigram[1], trigram[2]]) else {
                return Vec::new();
            };
            if smallest.is_none_or(|current| posting.len() < current.len()) {
                smallest = Some(posting);
            }
        }
        match smallest {
            // Verify the substring because a document may contain separate trigrams.
            Some(posting) => posting.iter().copied().filter(matches).collect(),
            None => (0..self.documents.len()).filter(matches).collect(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::SearchIndex;

    #[test]
    fn preserves_order_boundaries_and_utf8_substrings() {
        let index = SearchIndex::new(vec![
            vec!["ab".into(), "c".into(), "우유".into()],
            vec!["abcabc".into(), "우".into()],
            vec!["abca".into(), "😀".into()],
        ]);
        assert_eq!(index.find("abc"), vec![1, 2]);
        assert_eq!(index.find("c"), vec![0, 1, 2]);
        assert_eq!(index.find("우"), vec![0, 1]);
        assert_eq!(index.find("😀"), vec![2]);
        assert!(index.find("cabcx").is_empty());
    }
}
