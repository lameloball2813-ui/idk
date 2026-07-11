# bin/ — bundled native binaries (optional)

Place an **NVENC-capable `ffmpeg.exe`** here before building the Windows app to
bundle it into the installer, so end users don't need ffmpeg on their PATH.

Download a full build (includes `h264_nvenc` / `hevc_nvenc` / `av1_nvenc`) from:

  https://github.com/BtbN/FFmpeg-Builds/releases

Grab `ffmpeg-master-latest-win64-gpl.zip`, extract, and copy its
`bin\ffmpeg.exe` into this folder.

The binaries themselves are gitignored (they're large); this README is kept so
the folder exists in the repo.
