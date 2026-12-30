use log::{info, warn};
use std::fs::{File, OpenOptions};
use std::io::Read;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::sync::RwLock;

use std::fs::{metadata, rename};

/// Initializes the path for the Breezy log file.
///
/// This function determines the location of the log file based on the `BRZ_LOG`
/// environment variable or the default cache directory.
///
/// # Returns
///
/// Returns a `PathBuf` pointing to the log file location, or an `io::Error` if
/// the cache directory cannot be determined.
pub fn initialize_brz_log_filename() -> Result<PathBuf, std::io::Error> {
    let brz_log = std::env::var("BRZ_LOG").ok();
    if let Some(brz_log) = brz_log {
        Ok(PathBuf::from(brz_log))
    } else {
        let cache_dir = crate::bedding::cache_dir()?;
        Ok(cache_dir.join("brz.log"))
    }
}

/// Rolls over the trace log file if it exceeds the maximum size.
///
/// If the log file is larger than `MAX_LOG_SIZE` (4MB), it is renamed to
/// have a `.old` extension and a new log file is started.
///
/// # Arguments
///
/// * `trace_fname` - The path to the trace log file.
///
/// # Returns
///
/// Returns `Ok(())` if the rollover was successful, or an `io::Error` if
/// there was a problem accessing or renaming the file.
pub fn rollover_trace_maybe(trace_fname: &Path) -> io::Result<()> {
    /// Roll over the trace log file if it exceeds a certain size.

    const MAX_LOG_SIZE: u64 = 4 * (1 << 20); // 4 MB

    let size = metadata(trace_fname)?.len();
    if size <= MAX_LOG_SIZE {
        return Ok(());
    }

    let old_fname = trace_fname.with_extension("log.old");
    rename(trace_fname, old_fname)?;
    Ok(())
}

/// Open existing log file, or create with ownership and permissions
///
/// It inherits the ownership and permissions (masked by umask) from the containing directory
/// to cope better with being run under sudo with `$HOME` still set to the user's homedir.
pub fn open_or_create_log_file<P: AsRef<Path>>(filename: P) -> std::io::Result<File> {
    let mut flags = OpenOptions::new();

    flags.append(true);

    loop {
        match flags.open(filename.as_ref()) {
            Ok(fd) => return Ok(fd),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                let mut flags = OpenOptions::new();
                flags.create(true).truncate(true).write(true);

                match flags.open(&filename) {
                    Ok(fd) => {
                        // Copy ownership from containing directory.
                        breezy_osutils::file::copy_ownership_from_path(&filename, None)?;
                        return Ok(fd);
                    }
                    Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                    Err(e) => return Err(e),
                }
            }
            Err(e) => return Err(e),
        }
    }
}

static BRZ_LOG_FILENAME: once_cell::sync::Lazy<RwLock<Option<PathBuf>>> =
    once_cell::sync::Lazy::new(|| RwLock::new(None));

/// Gets the current Breezy log filename.
///
/// # Returns
///
/// Returns an `Option<PathBuf>` containing the current log file path,
/// or `None` if no log file is set.
pub fn get_brz_log_filename() -> Option<PathBuf> {
    let guard = BRZ_LOG_FILENAME.read().unwrap();
    guard.clone()
}

/// Sets the Breezy log filename.
///
/// # Arguments
///
/// * `filename` - The new path for the log file, or `None` to clear the current path.
pub fn set_brz_log_filename(filename: Option<&Path>) {
    let mut guard = BRZ_LOG_FILENAME.write().unwrap();
    *guard = filename.map(|p| p.to_path_buf());
}

/// Open the brz.log trace file.
///
/// If the log is more than a particular length, the old file is renamed to `brz.log.old`
/// and a new file is started. Otherwise, we append to the existing file.
///
/// This sets the global `_brz_log_filename`.
pub fn open_brz_log() -> Option<File> {
    // Route failures via the `log` facade so Python-side handlers (including
    // the test suite's in-memory log capture installed by
    // `breezy.trace.push_log_file`) receive the message instead of it being
    // written directly to stderr, which bypasses test redirection. The
    // target is "brz" so it lands on the same Python logger that holds the
    // BreezyTraceHandler.
    let filename = match initialize_brz_log_filename() {
        Ok(filename) => filename,
        Err(e) => {
            warn!(target: "brz", "failed to open trace file: {}", e);
            return None;
        }
    };
    set_brz_log_filename(Some(filename.as_path()));
    rollover_trace_maybe(&filename).ok();

    let mut brz_log_file = match open_or_create_log_file(&filename) {
        Ok(fd) => fd,
        Err(e) => {
            warn!(target: "brz", "failed to open trace file: {}: {}", filename.display(), e);
            // A permission-denied on the log file usually means the user
            // doesn't own it (e.g. it was created by root under sudo). Point
            // them at BRZ_LOG so they can redirect without chowning.
            if e.kind() == std::io::ErrorKind::PermissionDenied {
                warn!(
                    target: "brz",
                    "Set BRZ_LOG to another path (or /dev/null to disable) \
                     if the log file is not owned by you."
                );
            }
            return None;
        }
    };

    // Write a header to the log file if it is empty.
    if brz_log_file.metadata().ok().is_some_and(|md| md.len() == 0) {
        if let Err(e) = writeln!(
            brz_log_file,
            "this is a debug log for diagnosing/reporting problems in brz"
        ) {
            warn!(target: "brz", "failed to write to trace file: {}", e);
        }
        if let Err(e) = writeln!(
            brz_log_file,
            "you can delete or truncate this file, or include sections in"
        ) {
            warn!(target: "brz", "failed to write to trace file: {}", e);
        }
        if let Err(e) = writeln!(
            brz_log_file,
            "bug reports to https://bugs.launchpad.net/brz/+filebug"
        ) {
            warn!(target: "brz", "failed to write to trace file: {}", e);
        }
    }

    Some(brz_log_file)
}

/// A logger implementation that writes trace messages to a file.
///
/// This struct provides a logging implementation that writes messages to a file
/// with timestamps and process information. It can be configured to use either
/// a short or detailed format.
pub struct BreezyTraceLogger<F> {
    file: Mutex<F>,
    start_time: chrono::DateTime<chrono::Local>,
    short: bool,
    failing: AtomicBool,
}

impl<F: Write> BreezyTraceLogger<F> {
    /// Creates a new `BreezyTraceLogger` instance.
    ///
    /// # Arguments
    ///
    /// * `file` - The file to write log messages to.
    /// * `short` - If true, use a shorter log format without timestamps.
    pub fn new(file: F, short: bool) -> Self {
        let start_time = chrono::Local::now();
        let logger = Self {
            file: Mutex::new(file),
            short,
            start_time,
            failing: AtomicBool::new(false),
        };
        if !short {
            let start_time = breezy_osutils::time::format_local_date(
                start_time.timestamp(),
                None,
                breezy_osutils::time::Timezone::Local,
                None,
                true,
            );
            logger.write_entry(&(start_time + "\n"));
        }
        logger
    }

    /// Writes a message to the log file with a timestamp.
    ///
    /// # Arguments
    ///
    /// * `msg` - The message to log.
    pub fn mutter(&self, msg: &str) {
        let elapsed = chrono::Local::now().signed_duration_since(self.start_time);
        self.write_entry(&format!(
            "{:.3}  {msg}\n",
            elapsed.num_seconds() as f64 + elapsed.num_microseconds().unwrap() as f64 / 1_000_000.0
        ));
    }

    /// Writes an entry to the log file.
    ///
    /// Failing to log should not make the operation that is being logged fail,
    /// so only warn about it, once until writing works again.
    fn write_entry(&self, entry: &str) {
        let result = {
            let mut file = self.file.lock().unwrap();
            file.write_all(entry.as_bytes()).and_then(|()| file.flush())
        };
        match result {
            Ok(()) => self.failing.store(false, Ordering::Relaxed),
            Err(e) => {
                // The warning can end up in this logger as well, so mark it as
                // failing first.
                if !self.failing.swap(true, Ordering::Relaxed) {
                    warn!(target: "brz", "failed to write to trace file: {}", e);
                }
            }
        }
    }
}

impl Default for BreezyTraceLogger<File> {
    fn default() -> Self {
        let file = open_brz_log();
        Self::new(
            file.unwrap_or_else(|| panic!("failed to open trace file")),
            false,
        )
    }
}

impl Default for BreezyTraceLogger<Box<dyn Write + Send>> {
    fn default() -> Self {
        let file = open_brz_log();
        Self::new(
            Box::new(file.unwrap_or_else(|| panic!("failed to open trace file"))),
            false,
        )
    }
}

impl<F: Write + Send> log::Log for BreezyTraceLogger<F> {
    fn enabled(&self, metadata: &log::Metadata<'_>) -> bool {
        metadata.level() <= log::Level::Debug
    }

    fn log(&self, record: &log::Record<'_>) {
        if self.enabled(record.metadata()) {
            // Mimic the python log format:
            // r'[%(process)5d] %(asctime)s.%(msecs)03d %(levelname)s: %(message)s'
            let now = chrono::Local::now();
            let level = match record.level() {
                log::Level::Error => "ERROR",
                log::Level::Warn => "WARNING",
                log::Level::Info => "INFO",
                log::Level::Debug => "DEBUG",
                log::Level::Trace => "TRACE",
            };
            if self.short {
                self.write_entry(&format!("{:>8}  {}\n", level, record.args()));
            } else {
                self.write_entry(&format!(
                    "[{:5}] {}.{:03} {}: {}\n",
                    std::process::id(),
                    now.format("%Y-%m-%d %H:%M:%S"),
                    now.timestamp_subsec_millis(),
                    level,
                    record.args()
                ));
            }
        }
    }

    fn flush(&self) {
        self.file.lock().unwrap().flush().ok();
    }
}

const SHORT_FIELDS: [&str; 3] = ["VmPeak", "VmSize", "VmRSS"];

/// Logs memory usage information for debugging purposes.
///
/// This function writes memory usage information to the log file, which can be
/// helpful for diagnosing memory-related issues.
///
/// # Arguments
///
/// * `message` - A descriptive message to include with the memory information.
/// * `short` - If true, use a shorter log format.
#[cfg(unix)]
pub fn debug_memory_proc(message: &str, short: bool) {
    if let Ok(mut status_file) = File::open(format!("/proc/{}/status", std::process::id())) {
        let mut status = String::new();
        if status_file.read_to_string(&mut status).is_ok() {
            if !message.is_empty() {
                info!("{}", message);
            }
            for line in status.lines() {
                if !short {
                    info!("{}", line);
                } else {
                    for field in &SHORT_FIELDS {
                        if line.starts_with(field) {
                            info!("{}", line);
                            break;
                        }
                    }
                }
            }
        }
    }
}

/// Log memory usage information (no-op on Windows).
///
/// Reads `/proc/self/status` on Unix; no equivalent is wired up on Windows
/// yet, so this just logs the message.
#[cfg(windows)]
pub fn debug_memory_proc(message: &str, _short: bool) {
    if !message.is_empty() {
        info!("{}", message);
    }
}
