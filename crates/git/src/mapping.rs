//! Pure byte-level and mode helpers shared by the Bazaar-Git mapping.
//!
//! These mirror the free functions in `breezy/git/mapping.py`. They deal only
//! with bytes and integer file modes; anything touching Dulwich objects, the
//! mapping registry or `Revision` objects stays in Python.

pub use breezy_osutils::Kind;
use breezy_osutils::stat::{S_IFDIR, S_IFLNK, S_IFREG};

/// Git file mode for a gitlink (submodule / tree-reference), `S_IFGITLINK`
/// in Dulwich.
const S_IFGITLINK: u32 = 0o160000;

/// Escape special characters in a file id for Git storage.
pub fn escape_file_id(file_id: &[u8]) -> Vec<u8> {
    let mut ret = Vec::with_capacity(file_id.len());
    for &b in file_id {
        match b {
            b'_' => ret.extend_from_slice(b"__"),
            b' ' => ret.extend_from_slice(b"_s"),
            0x0c => ret.extend_from_slice(b"_c"),
            _ => ret.push(b),
        }
    }
    ret
}

/// Unescape a file id previously escaped by [`escape_file_id`].
pub fn unescape_file_id(file_id: &[u8]) -> Result<Vec<u8>, String> {
    let mut ret = Vec::with_capacity(file_id.len());
    let mut i = 0;
    while i < file_id.len() {
        if file_id[i] != b'_' {
            ret.push(file_id[i]);
        } else {
            match file_id.get(i + 1) {
                Some(b'_') => ret.push(b'_'),
                Some(b's') => ret.push(b' '),
                Some(b'c') => ret.push(0x0c),
                other => {
                    let repr = other.map(|b| vec![*b]).unwrap_or_default();
                    return Err(format!(
                        "unknown escape character {}",
                        String::from_utf8_lossy(&repr)
                    ));
                }
            }
            i += 1;
        }
        i += 1;
    }
    Ok(ret)
}

/// Normalise a person identifier into Git's `name <email>` form.
pub fn fix_person_identifier(text: &[u8]) -> Result<Vec<u8>, String> {
    let has_lt = text.contains(&b'<');
    let has_gt = text.contains(&b'>');

    let (username, email): (&[u8], &[u8]) = if !has_lt && !has_gt {
        (text, text)
    } else if !has_gt {
        let mut out = text.to_vec();
        out.push(b'>');
        return Ok(out);
    } else {
        let last_gt = rindex(text, b'>').unwrap();
        let last_lt = rindex(text, b'<');
        if last_lt.is_none_or(|lt| last_gt < lt) {
            return Err(String::from_utf8_lossy(text).into_owned());
        }
        // Mirror Python's `username, email = text.split(b"<", 2)[-2:]`: split
        // on at most the first two `<`, then take the last two segments. With
        // one `<` that is (before, after); with two or more it is
        // (between-first-and-second, after-second).
        let parts = split_max(text, b'<', 2);
        let (mut username, email_part) = (parts[parts.len() - 2], parts[parts.len() - 1]);
        let email = match email_part.iter().position(|&b| b == b'>') {
            Some(pos) => &email_part[..pos],
            None => email_part,
        };
        if username.last() == Some(&b' ') {
            username = &username[..username.len() - 1];
        }
        (username, email)
    };

    let mut out = Vec::with_capacity(username.len() + email.len() + 4);
    out.extend_from_slice(username);
    out.extend_from_slice(b" <");
    out.extend_from_slice(email);
    out.push(b'>');
    Ok(out)
}

fn rindex(haystack: &[u8], needle: u8) -> Option<usize> {
    haystack.iter().rposition(|&b| b == needle)
}

/// Split `haystack` on `needle`, capping at `maxsplit` splits, like Python's
/// `bytes.split(sep, maxsplit)`.
fn split_max(haystack: &[u8], needle: u8, maxsplit: usize) -> Vec<&[u8]> {
    let mut parts = Vec::new();
    let mut rest = haystack;
    for _ in 0..maxsplit {
        match rest.iter().position(|&b| b == needle) {
            Some(pos) => {
                parts.push(&rest[..pos]);
                rest = &rest[pos + 1..];
            }
            None => break,
        }
    }
    parts.push(rest);
    parts
}

/// The Bazaar inventory kind for a Git object mode.
pub fn mode_kind(mode: u32) -> Result<Kind, String> {
    let entry_kind = (mode & 0o700000) >> 15;
    if entry_kind == 0 {
        return Ok(Kind::Directory);
    }
    if entry_kind == 1 {
        let file_kind = (mode & 0o70000) >> 12;
        return match file_kind {
            0 => Ok(Kind::File),
            2 => Ok(Kind::Symlink),
            6 => Ok(Kind::TreeReference),
            _ => Err(format!("Unknown file kind {file_kind}, perms={mode:o}.")),
        };
    }
    Err(format!("Unknown kind, perms={mode}."))
}

/// The Git object mode for a Bazaar kind and executable flag.
pub fn object_mode(kind: Kind, executable: bool) -> u32 {
    match kind {
        Kind::Directory => S_IFDIR,
        Kind::Symlink => {
            let mut mode = S_IFLNK;
            if executable {
                mode |= 0o111;
            }
            mode
        }
        Kind::File => {
            let mut mode = S_IFREG | 0o644;
            if executable {
                mode |= 0o111;
            }
            mode
        }
        Kind::TreeReference => S_IFGITLINK,
    }
}

/// Parse a `git-svn-id` value into `(url, revision, uuid)`.
pub fn parse_git_svn_id(text: &str) -> Result<(String, i64, String), String> {
    let (head, uuid) = text
        .rsplit_once(' ')
        .ok_or_else(|| format!("no uuid in git-svn-id {text:?}"))?;
    let (full_url, rev) = head
        .rsplit_once('@')
        .ok_or_else(|| format!("no revision in git-svn-id {text:?}"))?;
    let rev: i64 = rev
        .parse()
        .map_err(|_| format!("invalid revision {rev:?} in git-svn-id"))?;
    Ok((full_url.to_string(), rev, uuid.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_escape_roundtrip() {
        for case in [&b""[..], b"foo", b"foo bar", b"a_b", b"\x0c", b"_ _c_s"] {
            let escaped = escape_file_id(case);
            assert_eq!(unescape_file_id(&escaped).unwrap(), case);
        }
    }

    #[test]
    fn test_escape_known_values() {
        assert_eq!(escape_file_id(b"foo bar"), b"foo_sbar");
        assert_eq!(escape_file_id(b"a_b"), b"a__b");
        assert_eq!(escape_file_id(b"\x0c"), b"_c");
    }

    #[test]
    fn test_unescape_unknown() {
        assert!(unescape_file_id(b"_x").is_err());
        assert!(unescape_file_id(b"_").is_err());
    }

    #[test]
    fn test_fix_person_plain() {
        assert_eq!(
            fix_person_identifier(b"Foo Bar").unwrap(),
            b"Foo Bar <Foo Bar>"
        );
    }

    #[test]
    fn test_fix_person_full() {
        assert_eq!(
            fix_person_identifier(b"Foo Bar <foo@example.com>").unwrap(),
            b"Foo Bar <foo@example.com>"
        );
    }

    #[test]
    fn test_fix_person_no_gt() {
        assert_eq!(
            fix_person_identifier(b"Foo Bar <foo@example.com").unwrap(),
            b"Foo Bar <foo@example.com>"
        );
    }

    #[test]
    fn test_fix_person_reversed() {
        assert!(fix_person_identifier(b"foo@example.com> <bar").is_err());
        assert!(fix_person_identifier(b"person >bar@blah.nl<").is_err());
    }

    #[test]
    fn test_fix_person_nested() {
        assert_eq!(
            fix_person_identifier(b"somebody <person <bar@blah.nl>>").unwrap(),
            b"person <bar@blah.nl>"
        );
        assert_eq!(
            fix_person_identifier(b"person<bar@blah.nl>").unwrap(),
            b"person <bar@blah.nl>"
        );
        assert_eq!(
            fix_person_identifier(b"Rohan Garg <rohangarg@kubuntu.org").unwrap(),
            b"Rohan Garg <rohangarg@kubuntu.org>"
        );
    }

    #[test]
    fn test_mode_kind() {
        assert_eq!(mode_kind(0o40000).unwrap(), Kind::Directory);
        assert_eq!(mode_kind(0o100644).unwrap(), Kind::File);
        assert_eq!(mode_kind(0o120000).unwrap(), Kind::Symlink);
        assert_eq!(mode_kind(0o160000).unwrap(), Kind::TreeReference);
    }

    #[test]
    fn test_object_mode() {
        assert_eq!(object_mode(Kind::Directory, false), 0o40000);
        assert_eq!(object_mode(Kind::File, false), 0o100644);
        assert_eq!(object_mode(Kind::File, true), 0o100755);
        assert_eq!(object_mode(Kind::Symlink, false), 0o120000);
        assert_eq!(object_mode(Kind::TreeReference, false), S_IFGITLINK);
    }

    #[test]
    fn test_parse_git_svn_id() {
        assert_eq!(
            parse_git_svn_id("https://example.com/repo@42 abc-uuid").unwrap(),
            (
                "https://example.com/repo".to_string(),
                42,
                "abc-uuid".to_string()
            )
        );
    }
}
