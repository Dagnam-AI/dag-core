//! What the engine bindings share: a caller's buffer, filled one chunk of rows at a time.

use dagnam_engine::EngineError;
use pyo3::buffer::{Element, PyBuffer};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyMemoryView, PySlice, PyString};

use super::borrow_utf8;

/// How many rows are computed, and held in Rust, at a time.
const CHUNK_ROWS: usize = 4096;

/// `out` as a writable, C-contiguous buffer of `T`; anything else, no buffer at all included, is
/// one `TypeError` that names `kind`.
pub(crate) fn writable<T: Element>(out: &Bound<'_, PyAny>, kind: &str) -> PyResult<PyBuffer<T>> {
    let wrong = || {
        PyTypeError::new_err(format!(
            "out must be a writable, C-contiguous {kind} buffer"
        ))
    };
    let buffer = PyBuffer::<T>::get(out).map_err(|_| wrong())?;
    if buffer.readonly() || !buffer.is_c_contiguous() {
        return Err(wrong());
    }
    Ok(buffer)
}

/// The `ValueError` of a call the engine refuses.
pub(crate) fn refused(error: EngineError) -> PyErr {
    PyValueError::new_err(error.to_string())
}

/// Fills `out`, `per_row` items for each of `texts`: `compute` gets the texts of a chunk, borrowed
/// from their `str` objects, and that chunk's items, and runs without the GIL; the items are
/// then copied into `out` with it, and signals are checked.
///
/// The caller has checked with [`writable`] that `out` is such a buffer, and that it holds
/// `texts.len() * per_row` items; `format` is the `struct` code of `T`.
pub(crate) fn fill<T: Element + Default + Send>(
    py: Python<'_>,
    texts: &[Bound<'_, PyString>],
    out: &Bound<'_, PyAny>,
    format: &str,
    per_row: usize,
    compute: impl Fn(&[&str], &mut [T]) -> Result<(), EngineError> + Send + Sync,
) -> PyResult<()> {
    // Nothing to write; and a view with a zero in its shape cannot be cast.
    if texts.is_empty() || per_row == 0 {
        return Ok(());
    }
    // PyO3's mutable slice of a buffer is deprecated as unsound, so each chunk is written
    // through `copy_from_slice` on its own part of one flat view of `out`.
    let flat = PyMemoryView::from(out)?
        .call_method1("cast", ("B",))?
        .call_method1("cast", (format,))?;
    let mut items = Vec::new();
    for (index, chunk) in texts.chunks(CHUNK_ROWS).enumerate() {
        let borrowed = chunk
            .iter()
            .map(borrow_utf8)
            .collect::<PyResult<Vec<&str>>>()?;
        items.resize(chunk.len() * per_row, T::default());
        py.detach(|| compute(&borrowed, &mut items))
            .map_err(refused)?;
        // Inside `out`, whose size was checked, so both ends fit an `isize`.
        let start = index * CHUNK_ROWS * per_row;
        let part = PySlice::new(
            py,
            start.cast_signed(),
            (start + items.len()).cast_signed(),
            1,
        );
        PyBuffer::<T>::get(&flat.get_item(part)?)?.copy_from_slice(py, &items)?;
        py.check_signals()?;
    }
    Ok(())
}
