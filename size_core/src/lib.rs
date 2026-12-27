//! A synchronous, single-owner cursor. Python can cancel by dropping it between
//! bounded slices. No Python callbacks, per-file FFI or UTF-8 conversion.

use std::collections::VecDeque;
use std::ffi::{CStr, CString, OsStr};
use std::fs::{self, ReadDir};
use std::os::raw::c_char;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};
use std::ptr;
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(C)]
struct Counts {
    size: u64,
    files: u64,
    directories: u64,
    errors: u64,
}

impl Counts {
    fn add_file(&mut self, bytes: u64) {
        self.files += 1;
        if let Some(size) = self.size.checked_add(bytes) {
            self.size = size;
        } else {
            // Repeated hard links to huge sparse files must not wrap a total.
            self.errors += 1;
        }
    }

    fn since(self, before: Self) -> Self {
        Self {
            size: self.size - before.size,
            files: self.files - before.files,
            directories: self.directories - before.directories,
            errors: self.errors - before.errors,
        }
    }
}

struct Directory {
    path: PathBuf,
    entries: ReadDir,
    before: Counts,
}

struct Scan {
    counts: Counts,
    stack: Vec<Directory>,
    subtrees: VecDeque<(CString, Counts)>,
    limit: usize,
}

impl Scan {
    fn new(path: &Path, limit: usize) -> Self {
        let mut scan = Self {
            counts: Counts::default(),
            stack: Vec::new(),
            subtrees: VecDeque::new(),
            limit,
        };
        match fs::symlink_metadata(path) {
            Ok(metadata) if metadata.is_symlink() => scan.counts.add_file(metadata.len()),
            Ok(metadata) if metadata.is_dir() => scan.enter(path.to_owned()),
            _ => scan.counts.errors += 1,
        }
        scan
    }

    fn enter(&mut self, path: PathBuf) {
        match fs::read_dir(&path) {
            Ok(entries) => self.stack.push(Directory {
                path,
                entries,
                // The directory itself belongs only to its parent's count.
                before: self.counts,
            }),
            Err(_) => self.counts.errors += 1,
        }
    }

    fn visit(&mut self) {
        let Some(directory) = self.stack.last_mut() else {
            return;
        };
        match directory.entries.next() {
            Some(Ok(entry)) => match entry.metadata() {
                // DirEntry::metadata, unlike fs::metadata, never follows links.
                Ok(metadata) if metadata.is_dir() => {
                    self.counts.directories += 1;
                    self.enter(entry.path());
                }
                Ok(metadata) => self.counts.add_file(metadata.len()),
                Err(_) => self.counts.errors += 1,
            },
            Some(Err(_)) => self.counts.errors += 1,
            None => {
                let directory = self.stack.pop().unwrap();
                if self.stack.is_empty() || self.limit == 0 || self.counts.errors != 0 {
                    return;
                }
                if self.subtrees.len() == self.limit {
                    self.subtrees.pop_front();
                }
                // Unix path components obtained from read_dir cannot contain NUL.
                let name = CString::new(directory.path.into_os_string().into_vec()).unwrap();
                self.subtrees
                    .push_back((name, self.counts.since(directory.before)));
            }
        }
    }

    fn advance(&mut self) -> bool {
        let start = Instant::now();
        for _ in 0..2048 {
            if self.stack.is_empty() || start.elapsed() >= Duration::from_millis(20) {
                break;
            }
            self.visit();
        }
        self.stack.is_empty()
    }
}

// v1 ABI for miller_sizes.py. One caller owns each handle from open to close.
// All count outputs point to caller-owned storage with the layout above.

// Safety: path points to a NUL-terminated Unix path for the duration of open.
#[no_mangle]
unsafe extern "C" fn miller_open_v1(path: *const c_char, limit: usize) -> *mut Scan {
    let bytes = unsafe { CStr::from_ptr(path) }.to_bytes();
    Box::into_raw(Box::new(Scan::new(
        Path::new(OsStr::from_bytes(bytes)),
        limit,
    )))
}

#[no_mangle]
extern "C" fn miller_advance_v1(scan: &mut Scan, out: &mut Counts) -> bool {
    let done = scan.advance();
    *out = scan.counts;
    done
}

// The returned name is borrowed until the next advance or close. ctypes copies it.
#[no_mangle]
extern "C" fn miller_subtree_v1(scan: &Scan, index: usize, out: &mut Counts) -> *const c_char {
    if let Some((name, counts)) = scan.subtrees.get(index) {
        *out = *counts;
        name.as_ptr()
    } else {
        ptr::null()
    }
}

// Safety: the caller passes a live handle from miller_open_v1 exactly once.
#[no_mangle]
unsafe extern "C" fn miller_close_v1(scan: *mut Scan) {
    drop(unsafe { Box::from_raw(scan) });
}

#[cfg(test)]
mod tests;
