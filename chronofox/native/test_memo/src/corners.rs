use std::{
    cell::{Cell, RefCell},
    ptr::{null, null_mut},
};
use windows_sys::Win32::{
    Foundation::{COLORREF, HWND, POINT, RECT, SIZE},
    Graphics::{Dwm::DwmFlush, Gdi::*},
    System::LibraryLoader::GetModuleHandleW,
    UI::WindowsAndMessaging::*,
};

use crate::{dip, wide, Palette};

struct CornerMask {
    radius: i32,
    pixels: Vec<u8>,
}

impl CornerMask {
    fn new(radius: i32) -> Self {
        const SAMPLES: i32 = 8;
        let limit = 2 * SAMPLES * radius;
        let mut pixels = Vec::with_capacity((radius * radius) as usize);
        for y in 0..radius {
            for x in 0..radius {
                let mut covered = 0;
                for sy in 0..SAMPLES {
                    for sx in 0..SAMPLES {
                        let dx = limit - (2 * (x * SAMPLES + sx) + 1);
                        let dy = limit - (2 * (y * SAMPLES + sy) + 1);
                        covered += i32::from(dx * dx + dy * dy <= limit * limit);
                    }
                }
                pixels.push((covered * 255 / (SAMPLES * SAMPLES)) as u8);
            }
        }
        Self { radius, pixels }
    }

    fn alpha(&self, x: i32, y: i32) -> u8 {
        self.pixels[(y * self.radius + x) as usize]
    }

    fn drag_inset(&self, y: i32) -> i32 {
        (0..self.radius)
            .find(|&x| self.alpha(x, y) >= 128)
            .unwrap_or(self.radius)
    }

    fn inset(&self, y: i32) -> i32 {
        (0..self.radius)
            .find(|&x| self.alpha(x, y) == 255)
            .unwrap_or(self.radius)
    }
}

fn edge_pixel(color: COLORREF, alpha: u8) -> u32 {
    if alpha == 0 || alpha == 255 {
        return 0;
    }
    let alpha = u32::from(alpha);
    let channel = |shift: u32| (((color >> shift) & 255u32) * alpha + 127) / 255;
    (alpha << 24) | (channel(0) << 16) | (channel(8) << 8) | channel(16)
}

pub(crate) struct Corners {
    windows: [HWND; 4],
    mask: RefCell<Option<CornerMask>>,
    geometry: Cell<Option<[i32; 4]>>,
    updating: Cell<bool>,
    resizing: Cell<bool>,
    uploaded_radius: Cell<i32>,
    failed: Cell<bool>,
}

impl Corners {
    pub(crate) unsafe fn new(owner: HWND) -> Option<Self> {
        let mut corners = Self {
            windows: [null_mut(); 4],
            mask: RefCell::new(None),
            geometry: Cell::new(None),
            updating: Cell::new(false),
            resizing: Cell::new(false),
            uploaded_radius: Cell::new(0),
            failed: Cell::new(false),
        };
        let class = wide("STATIC");
        for window in &mut corners.windows {
            // Owned popups follow the memo's stacking order. The alpha fringe passes clicks through.
            *window = CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
                class.as_ptr(),
                null(),
                WS_POPUP,
                0,
                0,
                0,
                0,
                owner,
                null_mut(),
                GetModuleHandleW(null()),
                null(),
            );
            if window.is_null() {
                return None;
            }
        }
        Some(corners)
    }

    pub(crate) unsafe fn suspend_for_resize(&self, owner: HWND, position: &WINDOWPOS) -> bool {
        if self.failed.get()
            || self.updating.get()
            || position.flags & SWP_NOSIZE != 0
            || IsWindowVisible(owner) == 0
            || IsIconic(owner) != 0
        {
            return false;
        }
        let mut current: RECT = std::mem::zeroed();
        if GetWindowRect(owner, &mut current) == 0
            || (position.cx, position.cy)
                == (current.right - current.left, current.bottom - current.top)
        {
            return false;
        }
        // The compositor can show the resized owner before the popups reach their new positions.
        // Keep the region's rounded shape, but hide its antialiasing layer before the size changes.
        if !self.resizing.replace(true) {
            for window in self.windows {
                SetWindowPos(
                    window,
                    null_mut(),
                    0,
                    0,
                    0,
                    0,
                    SWP_HIDEWINDOW
                        | SWP_NOACTIVATE
                        | SWP_NOZORDER
                        | SWP_NOOWNERZORDER
                        | SWP_NOMOVE
                        | SWP_NOSIZE,
                );
            }
        }
        let (old_width, old_height) = (current.right - current.left, current.bottom - current.top);
        let (width, height) = (old_width.min(position.cx), old_height.min(position.cy));
        if width > 0 && height > 0 && (width, height) != (old_width, old_height) {
            // Shrinking the HWND first slices through the old region and exposes square corners.
            // Fit the rounded region inside both sizes before Windows applies the new bounds.
            let radius = dip(owner, 14).min(width / 2).min(height / 2);
            let mut cached = self.mask.borrow_mut();
            if cached.as_ref().is_none_or(|mask| mask.radius != radius) {
                *cached = Some(CornerMask::new(radius));
            }
            if let Some(mask) = cached.as_ref() {
                self.updating.set(true);
                let clipped = clip_owner(owner, width, height, mask, true);
                if clipped && (position.cx > old_width || position.cy > old_height) {
                    // In a mixed-axis resize, present the rounded intersection before
                    // growing the other axis can expose an old rectangular surface edge.
                    RedrawWindow(
                        owner,
                        null(),
                        null_mut(),
                        RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW,
                    );
                    DwmFlush();
                }
                self.updating.set(false);
            }
        }
        true
    }

    pub(crate) unsafe fn resume(&self, owner: HWND, palette: Palette) {
        if self.resizing.replace(false) {
            self.geometry.set(None);
            self.sync(owner, palette);
        }
    }

    pub(crate) unsafe fn sync(&self, owner: HWND, palette: Palette) {
        // SetWindowRgn can send WM_WINDOWPOSCHANGED synchronously.
        if self.failed.get() || self.updating.replace(true) {
            return;
        }
        if !self.update(owner, palette) {
            self.failed.set(true);
            for window in self.windows {
                ShowWindow(window, SW_HIDE);
            }
            SetWindowRgn(owner, null_mut(), 1);
        }
        self.updating.set(false);
    }

    unsafe fn update(&self, owner: HWND, palette: Palette) -> bool {
        if IsWindowVisible(owner) == 0 || IsIconic(owner) != 0 {
            for window in self.windows {
                ShowWindow(window, SW_HIDE);
            }
            self.geometry.set(None);
            return true;
        }
        let mut rect: RECT = std::mem::zeroed();
        if GetWindowRect(owner, &mut rect) == 0 {
            return false;
        }
        let geometry = [
            rect.left,
            rect.top,
            rect.right - rect.left,
            rect.bottom - rect.top,
        ];
        let [left, top, width, height] = geometry;
        let radius = dip(owner, 14).min(width / 2).min(height / 2);
        if radius <= 0 {
            return false;
        }
        let previous = self.geometry.get();
        let mut cached_mask = self.mask.borrow_mut();
        let new_mask = cached_mask
            .as_ref()
            .is_none_or(|mask| mask.radius != radius);
        if previous == Some(geometry) && !new_mask {
            return true;
        }
        let points = [
            POINT { x: left, y: top },
            POINT {
                x: rect.right - radius,
                y: top,
            },
            POINT {
                x: left,
                y: rect.bottom - radius,
            },
            POINT {
                x: rect.right - radius,
                y: rect.bottom - radius,
            },
        ];
        if new_mask || previous.is_none_or(|old| old[2..] != geometry[2..]) {
            if new_mask {
                *cached_mask = Some(CornerMask::new(radius));
            }
            let Some(mask) = cached_mask.as_ref() else {
                return false;
            };
            if !clip_owner(owner, width, height, mask, self.resizing.get()) {
                return false;
            }
        }
        if self.resizing.get() {
            self.geometry.set(Some(geometry));
            return true;
        }
        if self.uploaded_radius.get() != radius {
            let Some(mask) = cached_mask.as_ref() else {
                return false;
            };
            for (index, (window, point)) in self.windows.into_iter().zip(points).enumerate() {
                let color = if index < 2 {
                    palette.header
                } else {
                    palette.background
                };
                if !upload_edge(window, point, mask, color, index) {
                    return false;
                }
            }
            self.uploaded_radius.set(radius);
        }

        let mut batch = BeginDeferWindowPos(4);
        for (window, point) in self.windows.into_iter().zip(points) {
            if batch.is_null() {
                return false;
            }
            batch = DeferWindowPos(
                batch,
                window,
                null_mut(),
                point.x,
                point.y,
                0,
                0,
                SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_SHOWWINDOW,
            );
        }
        if batch.is_null() || EndDeferWindowPos(batch) == 0 {
            return false;
        }
        self.geometry.set(Some(geometry));
        true
    }
}

impl Drop for Corners {
    fn drop(&mut self) {
        for &window in self.windows.iter().filter(|window| !window.is_null()) {
            // Windows also destroys these owned popups when their memo closes.
            unsafe {
                DestroyWindow(window);
            }
        }
    }
}

unsafe fn clip_owner(
    owner: HWND,
    width: i32,
    height: i32,
    mask: &CornerMask,
    resizing: bool,
) -> bool {
    let radius = mask.radius;
    let region = CreateRectRgn(0, radius, width, height - radius);
    let row = CreateRectRgn(0, 0, 0, 0);
    let mut ok = !region.is_null() && !row.is_null();
    if ok {
        // During resize the owner draws the entire contour, including the inner half of the
        // antialiasing band. At rest the separate alpha layers cover that band.
        for y in 0..radius {
            let inset = if resizing {
                mask.drag_inset(y)
            } else {
                mask.inset(y)
            };
            for top in [y, height - 1 - y] {
                if SetRectRgn(row, inset, top, width - inset, top + 1) == 0
                    || CombineRgn(region, region, row, RGN_OR) == 0
                {
                    ok = false;
                    break;
                }
            }
            if !ok {
                break;
            }
        }
    }
    DeleteObject(row);
    if ok && SetWindowRgn(owner, region, i32::from(!resizing)) != 0 {
        return true; // Ownership transfers to Windows.
    }
    DeleteObject(region);
    false
}

unsafe fn upload_edge(
    window: HWND,
    point: POINT,
    mask: &CornerMask,
    color: COLORREF,
    index: usize,
) -> bool {
    let radius = mask.radius;
    let dc = CreateCompatibleDC(null_mut());
    if dc.is_null() {
        return false;
    }
    let mut info: BITMAPINFO = std::mem::zeroed();
    info.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
    info.bmiHeader.biWidth = radius;
    info.bmiHeader.biHeight = -radius;
    info.bmiHeader.biPlanes = 1;
    info.bmiHeader.biBitCount = 32;
    let mut bits = null_mut();
    let bitmap = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &mut bits, null_mut(), 0);
    let updated = if bitmap.is_null() {
        false
    } else {
        let buffer = std::slice::from_raw_parts_mut(bits.cast::<u32>(), mask.pixels.len());
        for y in 0..radius {
            for x in 0..radius {
                let sample_x = if index.is_multiple_of(2) {
                    x
                } else {
                    radius - 1 - x
                };
                let sample_y = if index < 2 { y } else { radius - 1 - y };
                buffer[(y * radius + x) as usize] =
                    edge_pixel(color, mask.alpha(sample_x, sample_y));
            }
        }
        let old = SelectObject(dc, bitmap);
        let size = SIZE {
            cx: radius,
            cy: radius,
        };
        let origin = POINT { x: 0, y: 0 };
        let blend = BLENDFUNCTION {
            BlendOp: AC_SRC_OVER as u8,
            BlendFlags: 0,
            SourceConstantAlpha: 255,
            AlphaFormat: AC_SRC_ALPHA as u8,
        };
        let result = !old.is_null()
            && UpdateLayeredWindow(
                window,
                null_mut(),
                &point,
                &size,
                dc,
                &origin,
                0,
                &blend,
                ULW_ALPHA,
            ) != 0;
        if !old.is_null() {
            SelectObject(dc, old);
        }
        DeleteObject(bitmap);
        result
    };
    DeleteDC(dc);
    updated
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn corner_has_transparent_smoothed_and_opaque_pixels_at_each_scale() {
        for radius in [14, 18, 21, 28] {
            let mask = CornerMask::new(radius);
            assert_eq!(mask.alpha(0, 0), 0);
            assert_eq!(mask.alpha(radius - 1, radius - 1), 255);
            assert!(mask.pixels.iter().any(|&alpha| alpha > 0 && alpha < 255));
            for y in 0..radius {
                for x in 0..radius {
                    assert_eq!(mask.alpha(x, y), mask.alpha(y, x));
                    assert_eq!(x >= mask.inset(y), mask.alpha(x, y) == 255);
                }
            }
        }
    }

    #[test]
    fn drag_outline_uses_half_coverage_and_keeps_the_rounded_cutout() {
        for radius in [14, 18, 21, 28] {
            let mask = CornerMask::new(radius);
            assert!(mask.drag_inset(0) > 0);
            assert!(mask.drag_inset(0) < mask.inset(0));
            for y in 0..radius {
                for x in 0..radius {
                    assert_eq!(x >= mask.drag_inset(y), mask.alpha(x, y) >= 128);
                }
            }
        }
    }

    #[test]
    fn layered_pixels_keep_only_the_antialiased_edge_in_premultiplied_bgra() {
        assert_eq!(edge_pixel(0x0030_2010, 0), 0);
        assert_eq!(edge_pixel(0x0030_2010, 255), 0);
        assert_eq!(edge_pixel(0x0030_2010, 128), 0x8008_1018);
    }
}
