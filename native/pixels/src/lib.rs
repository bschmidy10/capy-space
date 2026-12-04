//! Connected components for Capy's small diagram masks.

use std::slice;

pub const MAX_SIDE: usize = 640;
pub const MAX_COMPONENTS: usize = 96;
const INVALID: i32 = -1;
const FRAGMENTED: i32 = -2;

/// Eight-connected components in raster seed order and breadth-first pixel order.
/// A zero mask value is background. Indices refer to the original, unpadded mask.
/// Offsets delimit the output slice for each connected component.
fn label(width: usize, height: usize, mask: &[u8], indices: &mut [u32], offsets: &mut [u32]) -> i32 {
    if width == 0 || height == 0 || width > MAX_SIDE || height > MAX_SIDE
        || mask.len() != width * height || offsets.len() < MAX_COMPONENTS + 1
    {
        return INVALID;
    }
    let stride = width + 2;
    let mut pending = vec![0; stride * (height + 2)];
    for (y, row) in mask.chunks_exact(width).enumerate() {
        let start = (y + 1) * stride + 1;
        pending[start..start + width].copy_from_slice(row);
    }

    let mut count = 0;
    let mut used = 0;
    offsets[0] = 0;
    let mut queue = Vec::new();
    for y in 0..height {
        for x in 0..width {
            let seed = (y + 1) * stride + x + 1;
            if pending[seed] == 0 { continue; }
            if count == MAX_COMPONENTS { return FRAGMENTED; }
            queue.clear();
            queue.push(seed);
            pending[seed] = 0;
            let mut head = 0;
            while head < queue.len() {
                let pixel = queue[head];
                head += 1;
                if used == indices.len() { return INVALID; }
                indices[used] = ((pixel / stride - 1) * width + pixel % stride - 1) as u32;
                used += 1;
                for neighbor in [
                    pixel - stride - 1, pixel - stride, pixel - stride + 1,
                    pixel - 1, pixel + 1,
                    pixel + stride - 1, pixel + stride, pixel + stride + 1,
                ] {
                    if pending[neighbor] != 0 {
                        pending[neighbor] = 0;
                        queue.push(neighbor);
                    }
                }
            }
            count += 1;
            offsets[count] = used as u32;
        }
    }
    count as i32
}

/// Write at most 96 components. Negative values invalidate all outputs.
///
/// # Safety
/// The caller must provide three valid, aligned, non-overlapping buffers with
/// the indicated lengths, valid for the call. Only the first component count
/// plus one offsets and the indices they delimit are initialized on success.
#[no_mangle]
pub unsafe extern "C" fn capy_label_components_v1(
    width: usize, height: usize, mask: *const u8, mask_len: usize,
    indices: *mut u32, indices_len: usize, offsets: *mut u32, offsets_len: usize,
) -> i32 {
    if width == 0 || height == 0 || width > MAX_SIDE || height > MAX_SIDE
        || mask_len != width * height || indices_len > mask_len
        || offsets_len != MAX_COMPONENTS + 1
        || mask.is_null() || indices.is_null() || offsets.is_null()
    {
        return INVALID;
    }
    label(width, height, slice::from_raw_parts(mask, mask_len),
          slice::from_raw_parts_mut(indices, indices_len),
          slice::from_raw_parts_mut(offsets, offsets_len))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn diagonals_connect_and_rows_do_not_wrap() {
        let mask = [1,0,0,0,1, 0,1,0,0,0, 0,0,1,0,0];
        let mut indices = [0; 4];
        let mut offsets = [0; MAX_COMPONENTS + 1];
        assert_eq!(label(5, 3, &mask, &mut indices, &mut offsets), 2);
        assert_eq!(indices, [0, 6, 12, 4]);
        assert_eq!(offsets[..3], [0,3,4]);
    }

    #[test]
    fn fragmented_frame_is_discarded() {
        let mask: Vec<u8> = (0..195).map(|x| u8::from(x % 2 == 0)).collect();
        assert_eq!(label(195, 1, &mask, &mut [0; 195], &mut [0; 97]), FRAGMENTED);
    }

    #[test]
    fn empty_and_short_buffers() {
        assert_eq!(label(1, 1, &[0], &mut [], &mut [0; 97]), 0);
        assert_eq!(label(1, 1, &[1], &mut [], &mut [0; 97]), INVALID);
        assert_eq!(label(1, 1, &[1], &mut [0], &mut [0]), INVALID);
    }
}
