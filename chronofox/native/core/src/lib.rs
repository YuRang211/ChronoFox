mod calendar;
mod quick_input;
mod search;

use std::{
    collections::HashMap,
    ffi::{c_char, CStr, CString},
    panic::{catch_unwind, AssertUnwindSafe},
    ptr::null_mut,
};

use search::SearchIndex;

fn guarded<T>(operation: impl FnOnce() -> Option<*mut T>) -> *mut T {
    catch_unwind(AssertUnwindSafe(operation))
        .ok()
        .flatten()
        .unwrap_or(null_mut())
}

fn response(value: &serde_json::Value) -> Option<*mut c_char> {
    CString::new(serde_json::to_vec(value).ok()?)
        .ok()
        .map(CString::into_raw)
}

#[no_mangle]
pub extern "C" fn cf_core_version() -> u32 {
    1
}

/// # Safety
/// Input must be a valid, nul-terminated JSON string for this call.
#[no_mangle]
pub unsafe extern "C" fn cf_search_build(data: *const c_char) -> *mut SearchIndex {
    guarded(|| {
        let input = CStr::from_ptr(data);
        let docs = serde_json::from_slice(input.to_bytes()).ok()?;
        Some(Box::into_raw(Box::new(SearchIndex::new(docs))))
    })
}

/// # Safety
/// The index must be live during this call and the query must be a nul-terminated JSON string.
#[no_mangle]
pub unsafe extern "C" fn cf_search_find(
    index: *const SearchIndex,
    data: *const c_char,
) -> *mut c_char {
    guarded(|| {
        let query: String = serde_json::from_slice(CStr::from_ptr(data).to_bytes()).ok()?;
        response(&serde_json::json!(index.as_ref()?.find(&query)))
    })
}

/// # Safety
/// The pointer must be an index returned by cf_search_build and not previously freed.
#[no_mangle]
pub unsafe extern "C" fn cf_search_free(index: *mut SearchIndex) {
    drop(Box::from_raw(index));
}

/// # Safety
/// Input must be a valid, nul-terminated JSON string for this call.
#[no_mangle]
pub unsafe extern "C" fn cf_calendar(data: *const c_char) -> *mut c_char {
    guarded(|| {
        let (days, plans, include_lanes): (Vec<u32>, Vec<calendar::Plan>, bool) =
            serde_json::from_slice(CStr::from_ptr(data).to_bytes()).ok()?;
        response(&serde_json::json!(calendar::layout(
            &days,
            &plans,
            include_lanes
        )))
    })
}

/// # Safety
/// A non-null input must point to a valid, nul-terminated JSON string for this call.
#[no_mangle]
pub unsafe extern "C" fn cf_quick_input(data: *const c_char) -> *mut c_char {
    if data.is_null() {
        return null_mut();
    }
    guarded(|| {
        type Request = (String, HashMap<char, u8>, (i64, i64, i64));
        let (text, classes, (day, year, minute)): Request =
            serde_json::from_slice(CStr::from_ptr(data).to_bytes()).ok()?;
        let now = quick_input::Now::new(day, year, minute)?;
        response(&quick_input::parse(&text, &classes, now))
    })
}

/// # Safety
/// The pointer must be an output returned by this library and not previously freed.
#[no_mangle]
pub unsafe extern "C" fn cf_result_free(output: *mut c_char) {
    drop(CString::from_raw(output));
}
