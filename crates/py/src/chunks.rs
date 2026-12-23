//! What the engine bindings share: a caller's buffer, filled one bounded chunk at a time, from
//! texts that are read without leaving anything behind in the caller's `str` objects.

use std::ffi::CStr;

use dagnam_engine::{EngineError, Run, pack_ids, token_ids};
use pyo3::buffer::{Element, PyBuffer, PyUntypedBuffer};
use pyo3::exceptions::{PyMemoryError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyMemoryView, PySlice, PyString};

use super::{borrow_utf8, surrogates_without_text};

/// The most rows of one chunk.
const CHUNK_ROWS: usize = 4096;
/// The most ids held in Rust at a time: 1 MiB of int32.
const CHUNK_ITEMS: usize = 1 << 18;
/// A chunk takes no further text once it holds this many bytes of text, so a copy of a chunk's
/// texts is this and at most one text more, and signals are checked at least this often.
const CHUNK_BYTES: usize = 1 << 20;

/// A kind of `out`: the `struct` codes of its items, the code of the flat view written through,
/// and its name in an error.
#[derive(Clone, Copy)]
pub(crate) struct Kind {
    codes: &'static [u8],
    view: &'static str,
    name: &'static str,
}

/// `l` is a 4-byte item where a C long is (numpy's int32 on Windows); the size is checked too.
pub(crate) const INT32: Kind = Kind {
    codes: b"il",
    view: "i",
    name: "int32",
};
pub(crate) const FLOAT64: Kind = Kind {
    codes: b"d",
    view: "d",
    name: "float64",
};

fn wrong_buffer(kind: Kind) -> PyErr {
    PyTypeError::new_err(format!(
        "out must be a writable, C-contiguous {} buffer in native byte order",
        kind.name
    ))
}

/// Whether a buffer of this `struct` format holds `codes` items in this machine's byte order.
/// (`PyO3`'s own check takes `>` on a little-endian machine and refuses `<`.)
fn is_native(format: &CStr, codes: &[u8]) -> bool {
    let own = if cfg!(target_endian = "little") {
        b'<'
    } else {
        b'>'
    };
    let code = match format.to_bytes() {
        [b'@' | b'=', code] | [code] => code,
        [order, code] if *order == own => code,
        _ => return false,
    };
    codes.contains(code)
}

/// A caller's `out` that passed [`writable`]: a `memoryview` of it and that view's buffer. Both
/// hold the export, so `out` cannot be resized while this lives.
pub(crate) struct Out<'py> {
    view: Bound<'py, PyMemoryView>,
    buffer: PyUntypedBuffer,
}

impl Out<'_> {
    pub(crate) fn item_count(&self) -> usize {
        self.buffer.item_count()
    }
}

/// `out` as a writable, C-contiguous buffer of native `T`; anything else, no buffer at all
/// included, is one `TypeError`. An empty one passes wherever its address is (that of an empty
/// `array.array` is not aligned).
pub(crate) fn writable<'py, T>(out: &Bound<'py, PyAny>, kind: Kind) -> PyResult<Out<'py>> {
    // Through a `memoryview`, which fills in the strides: a `ctypes` array gives none, and
    // `PyO3` refuses a buffer without them.
    let view = PyMemoryView::from(out).map_err(|_| wrong_buffer(kind))?;
    let buffer = PyUntypedBuffer::get(&view).map_err(|_| wrong_buffer(kind))?;
    if buffer.item_size() != size_of::<T>()
        || !is_native(buffer.format(), kind.codes)
        || buffer.readonly()
        || !buffer.is_c_contiguous()
    {
        return Err(wrong_buffer(kind));
    }
    Ok(Out { view, buffer })
}

/// The `ValueError` of a call the engine refuses.
pub(crate) fn refused(error: EngineError) -> PyErr {
    PyValueError::new_err(error.to_string())
}

/// A text of the caller's for as long as one chunk. `to_str` of a text that is not ASCII would
/// keep a UTF-8 copy inside the `str` for the rest of its life, so such a text is encoded into a
/// `bytes` object that goes with the chunk.
enum Held<'a, 'py> {
    Ascii(&'a str),
    Encoded(Bound<'py, PyBytes>),
}

impl<'a, 'py> Held<'a, 'py> {
    fn new(text: &'a Bound<'py, PyString>) -> PyResult<Self> {
        if text
            .call_method0(pyo3::intern!(text.py(), "isascii"))?
            .is_truthy()?
        {
            return borrow_utf8(text).map(Self::Ascii);
        }
        text.encode_utf8()
            .map(Self::Encoded)
            .map_err(|error| surrogates_without_text(text.py(), error))
    }

    fn as_str(&self) -> PyResult<&str> {
        match self {
            Self::Ascii(text) => Ok(text),
            // Python encoded it, so it reads back.
            Self::Encoded(bytes) => std::str::from_utf8(bytes.as_bytes())
                .map_err(|_| PyRuntimeError::new_err("the UTF-8 of a str did not read back")),
        }
    }

    /// Its length in bytes of UTF-8.
    fn len(&self) -> usize {
        match self {
            Self::Ascii(text) => text.len(),
            Self::Encoded(bytes) => bytes.as_bytes().len(),
        }
    }
}

/// Runs `with` on `text`, held as a chunk holds one.
pub(crate) fn with_text<R>(
    text: &Bound<'_, PyString>,
    with: impl FnOnce(&str) -> PyResult<R>,
) -> PyResult<R> {
    with(Held::new(text)?.as_str()?)
}

/// Room for `items` items, or a `MemoryError`: never an abort.
fn reserved<T>(items: usize) -> PyResult<Vec<T>> {
    let mut room = Vec::new();
    room.try_reserve_exact(items)
        .map_err(|_| PyMemoryError::new_err("out of memory for one chunk"))?;
    Ok(room)
}

/// One flat view of `out`, written a part at a time.
struct Flat<'py>(Bound<'py, PyAny>);

impl<'py> Flat<'py> {
    /// `out` holds at least one item (a view with a zero in its shape cannot be cast).
    fn new<T: Element>(out: &Out<'py>, kind: Kind) -> PyResult<Self> {
        let flat = out
            .view
            .call_method1("cast", ("B",))?
            .call_method1("cast", (kind.view,))?;
        // Refuses an address that is not aligned for `T`, before anything is written.
        PyBuffer::<T>::get(&flat).map_err(|_| wrong_buffer(kind))?;
        Ok(Self(flat))
    }

    /// Copies `items` to `start..`, inside `out` (whose size the caller checked, so both ends
    /// fit an `isize`). `PyO3`'s mutable slice of a buffer is deprecated as unsound, hence a
    /// part of the view and `copy_from_slice`.
    fn write<T: Element>(&self, start: usize, items: &[T]) -> PyResult<()> {
        let part = PySlice::new(
            self.0.py(),
            start.cast_signed(),
            (start + items.len()).cast_signed(),
            1,
        );
        PyBuffer::<T>::get(&self.0.get_item(part)?)?.copy_from_slice(self.0.py(), items)
    }
}

/// The texts of the chunk that starts at `first`: at most `CHUNK_ROWS`, and none further once
/// they hold `CHUNK_BYTES`; at least one.
fn hold<'a, 'py>(texts: &'a [Bound<'py, PyString>], first: usize) -> PyResult<Vec<Held<'a, 'py>>> {
    let mut held = Vec::with_capacity(CHUNK_ROWS.min(texts.len() - first));
    let mut bytes = 0;
    for text in texts.iter().skip(first).take(CHUNK_ROWS) {
        let text = Held::new(text)?;
        bytes += text.len();
        held.push(text);
        if bytes >= CHUNK_BYTES {
            break;
        }
    }
    Ok(held)
}

/// Writes into `out`, `length` items per text, the ids of each text's first `length` tokens, and
/// nothing else: the caller zeroed it. A chunk of texts is tokenised without the GIL into at most
/// `CHUNK_ITEMS` ids at a time, which are then copied into `out` with it, and signals are
/// checked. No more is held, however long a row is.
///
/// The caller has checked `vocab`, and that `out` holds `texts.len() * length` items, at least
/// one.
pub(crate) fn fill_ids(
    py: Python<'_>,
    texts: &[Bound<'_, PyString>],
    out: &Out<'_>,
    vocab: u32,
    length: usize,
) -> PyResult<()> {
    let flat = Flat::new::<i32>(out, INT32)?;
    let room = out.item_count().min(CHUNK_ITEMS);
    let mut ids = reserved::<i32>(room)?;
    // At most one run for each row of a chunk.
    let mut runs = reserved::<Run>(CHUNK_ROWS)?;
    let mut first = 0;
    while first < texts.len() {
        let held = hold(texts, first)?;
        let mut rows = Vec::with_capacity(held.len());
        for (row, text) in (first..).zip(&held) {
            let row_ids = token_ids(text.as_str()?, vocab).map_err(refused)?;
            rows.push((row * length, row_ids.take(length)));
        }
        first += held.len();
        let mut rows = rows.into_iter();
        let mut open = None;
        let mut more = true;
        while more {
            more = py.detach(|| pack_ids(&mut rows, &mut open, room, &mut ids, &mut runs));
            let mut rest = ids.as_slice();
            for run in &runs {
                // The runs' lengths add up to that of `ids`.
                let (part, after) = rest.split_at(run.len);
                flat.write(run.at, part)?;
                rest = after;
            }
            py.check_signals()?;
        }
    }
    Ok(())
}

/// Fills `out`, one float64 per text, every item: `compute` gets the texts of a chunk and that
/// chunk's items, and runs without the GIL; the items are then copied into `out` with it, and
/// signals are checked.
///
/// The caller has checked that `out` holds `texts.len()` items.
pub(crate) fn fill_units(
    py: Python<'_>,
    texts: &[Bound<'_, PyString>],
    out: &Out<'_>,
    compute: impl Fn(&[&str], &mut [f64]) -> Result<(), EngineError> + Send + Sync,
) -> PyResult<()> {
    if texts.is_empty() {
        return Ok(());
    }
    let flat = Flat::new::<f64>(out, FLOAT64)?;
    let mut items = reserved::<f64>(CHUNK_ROWS.min(texts.len()))?;
    let mut first = 0;
    while first < texts.len() {
        let held = hold(texts, first)?;
        let borrowed = held
            .iter()
            .map(Held::as_str)
            .collect::<PyResult<Vec<&str>>>()?;
        // Within the room reserved: nothing is allocated here.
        items.resize(held.len(), 0.0);
        py.detach(|| compute(&borrowed, &mut items))
            .map_err(refused)?;
        flat.write(first, &items)?;
        first += held.len();
        py.check_signals()?;
    }
    Ok(())
}
