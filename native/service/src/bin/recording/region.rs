//! A full frame is used only for choosing a crop, in anonymous memory. Only the cropped stream is encoded.
use super::{Encoder, Portal, Result, pipeline};
use std::fs::File;
use std::io::{self, Read, Seek, Write};
use std::process::Command;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    mpsc::Receiver,
};
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) struct Crop {
    pub frame: [u32; 2],
    pub rect: [u32; 4],
}

impl Crop {
    fn new(frame: [u32; 2], rect: [u32; 4]) -> Result<Self> {
        let [w, h] = frame;
        let [x, y, width, height] = rect;
        if width < 2 || height < 2 || width > w || height > h || x > w - width || y > h - height {
            return Err("crop outside confirmed source".into());
        }
        Ok(Self { frame, rect })
    }

    pub fn add_filters(self, cmd: &mut Command) {
        let [x, y, w, h] = self.rect;
        let [fw, fh] = self.frame;
        // Crop packed pixels before chroma subsampling, including odd offsets.
        // No scaler is allowed to change the coordinate system after confirmation.
        cmd.args([
            "!",
            "videoconvert",
            "!",
            &format!("video/x-raw,format=RGBx,width={fw},height={fh}"),
            "!",
            "videocrop",
            &format!("left={x}"),
            &format!("top={y}"),
            &format!("right={}", fw - x - w),
            &format!("bottom={}", fh - y - h),
        ]);
    }
}

pub(super) fn choose(
    portal: &Portal,
    node: u32,
    stop: &AtomicBool,
    selection: &Receiver<[u32; 4]>,
) -> Result<Option<Crop>> {
    // KDE grants the stream while its source chooser is fading out.
    let consent = Instant::now();
    while consent.elapsed() < Duration::from_millis(400) {
        if stop.load(Ordering::Acquire) || portal.closed.load(Ordering::Acquire) {
            return Ok(None);
        }
        portal.poll()?;
    }
    let mut image = File::from(rustix::fs::memfd_create(
        "lumen-region-preview",
        rustix::fs::MemfdFlags::CLOEXEC,
    )?);
    let mut command = pipeline(portal.remote()?, node, &image)?;
    command.args([
        "num-buffers=1",
        "!",
        "videoconvert",
        "!",
        "pngenc",
        "compression-level=1",
        "!",
        "fdsink",
        "fd=1",
    ]);
    let mut snapshot = Encoder(command.spawn()?);
    let start = Instant::now();
    loop {
        if stop.load(Ordering::Acquire) || portal.closed.load(Ordering::Acquire) {
            return Ok(None);
        }
        if let Some(status) = snapshot.0.try_wait()? {
            if !status.success() {
                return Err("preview failed".into());
            }
            break;
        }
        if start.elapsed() > Duration::from_secs(10) {
            return Err("no preview frame".into());
        }
        portal.poll()?;
    }
    drop(snapshot);
    let length = image.metadata()?.len();
    if !(24..=128 * 1024 * 1024).contains(&length) {
        return Err("invalid preview size".into());
    }
    let mut header = [0; 24];
    image.rewind()?;
    image.read_exact(&mut header)?;
    if &header[..8] != b"\x89PNG\r\n\x1a\n" || &header[12..16] != b"IHDR" {
        return Err("invalid preview".into());
    }
    let frame = [
        u32::from_be_bytes(header[16..20].try_into()?),
        u32::from_be_bytes(header[20..24].try_into()?),
    ];
    image.rewind()?;
    let mut output = io::stdout().lock();
    writeln!(output, "preview {length}")?;
    io::copy(&mut image, &mut output)?;
    output.flush()?;
    drop(output);
    drop(image);
    loop {
        if stop.load(Ordering::Acquire) || portal.closed.load(Ordering::Acquire) {
            return Ok(None);
        }
        if let Ok(rect) = selection.try_recv() {
            return Ok(Some(Crop::new(frame, rect)?));
        }
        portal.poll()?;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crop_is_validated_in_the_original_pixel_grid() {
        assert!(Crop::new([1600, 1000], [73, 51, 401, 279]).is_ok());
        assert!(Crop::new([1600, 1000], [1598, 998, 2, 2]).is_ok());
        for rect in [
            [1599, 998, 2, 2],
            [0, 0, 0, 50],
            [0, 0, 1601, 2],
            [0, u32::MAX, 2, 2],
        ] {
            assert!(Crop::new([1600, 1000], rect).is_err());
        }
    }
}
