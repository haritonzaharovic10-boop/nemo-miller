use super::*;
use std::os::unix::fs::{symlink, DirBuilderExt};
use std::time::{SystemTime, UNIX_EPOCH};

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path =
            std::env::temp_dir().join(format!("miller-sizes-{}-{nonce}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
        Self(path)
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn one_walk_counts_each_name_and_retains_bounded_postorder_summaries() {
    let root = Fixture::new();
    let nested = root.0.join(OsStr::from_bytes(b"dir-\xfe"));
    fs::create_dir_all(nested.join("empty")).unwrap();
    fs::write(nested.join("file"), b"abc").unwrap();
    fs::hard_link(nested.join("file"), root.0.join("second-name")).unwrap();
    symlink("..", nested.join("back")).unwrap();

    let mut scan = Scan::new(&root.0, 1);
    while !scan.advance() {}
    assert_eq!(
        scan.counts,
        Counts {
            size: 8,
            files: 3,
            directories: 2,
            errors: 0
        }
    );
    assert_eq!(scan.subtrees.len(), 1);
    let (path, counts) = &scan.subtrees[0];
    assert_eq!(path.as_bytes(), nested.as_os_str().as_bytes());
    assert_eq!(
        *counts,
        Counts {
            size: 5,
            files: 2,
            directories: 1,
            errors: 0
        }
    );
}

#[test]
fn root_link_is_a_file_even_if_dangling_but_missing_root_is_an_error() {
    let root = Fixture::new();
    let link = root.0.join("link");
    symlink("absent", &link).unwrap();
    let mut scan = Scan::new(&link, 0);
    assert!(scan.advance());
    assert_eq!(
        scan.counts,
        Counts {
            size: 6,
            files: 1,
            ..Counts::default()
        }
    );
    assert_eq!(Scan::new(&root.0.join("absent"), 0).counts.errors, 1);
}

#[test]
fn byte_overflow_is_partial_not_a_wrapped_complete_result() {
    let mut counts = Counts::default();
    counts.add_file(u64::MAX);
    counts.add_file(1);
    assert_eq!(counts.size, u64::MAX);
    assert_eq!(counts.errors, 1);
}
