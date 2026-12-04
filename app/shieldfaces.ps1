# Windows PowerShell 5.1, one request. All binary fields are little endian.
# stdin: uint16 width, height, then packed Gray8 pixels. stdout: uint16 count,
# then uint16 x, y, width, height per face. Nonzero exit invalidates any reply.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-StrictMode -Version 3
try {
    $reader = [IO.BinaryReader]::new([Console]::OpenStandardInput())
    $width = [int]$reader.ReadUInt16()
    $height = [int]$reader.ReadUInt16()
    if ($width -lt 1 -or $height -lt 1 -or $width -gt 1280 -or $height -gt 1280) { exit 1 }
    $length = $width * $height
    $pixels = $reader.ReadBytes($length)
    if ($pixels.Length -ne $length -or $reader.BaseStream.ReadByte() -ne -1) { exit 1 }

    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $detectorType = [Windows.Media.FaceAnalysis.FaceDetector, Windows.Media.FaceAnalysis, ContentType=WindowsRuntime]
    $bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $gray8 = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Graphics.Imaging, ContentType=WindowsRuntime]::Gray8
    if (!$detectorType::IsSupported -or !$detectorType::IsBitmapPixelFormatSupported($gray8)) { exit 1 }

    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
            $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    $creation = $asTask.MakeGenericMethod($detectorType).Invoke($null, @($detectorType::CreateAsync()))
    $detector = $creation.GetAwaiter().GetResult()

    $buffer = [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer($pixels)
    $bitmap = $bitmapType::CreateCopyFromBuffer($buffer, $gray8, $width, $height)
    try {
        $method = $detectorType.GetMethods() | Where-Object {
            $_.Name -eq 'DetectFacesAsync' -and $_.GetParameters().Count -eq 1
        }
        $listType = $method.ReturnType.GenericTypeArguments[0]
        $detection = $asTask.MakeGenericMethod($listType).Invoke($null, @($detector.DetectFacesAsync($bitmap)))
        $faces = $detection.GetAwaiter().GetResult()
        # The runtime projects the vector as a COM object. Access its typed IList
        # interfaces explicitly so a projection failure never looks like zero faces.
        $collection = $listType.GetInterfaces() | Where-Object Name -eq 'ICollection`1'
        $count = $collection.GetProperty('Count').GetValue($faces, $null)
        if ($count -gt 1024) { exit 1 }
        $item = $listType.GetProperty('Item')
        $writer = [IO.BinaryWriter]::new([Console]::OpenStandardOutput())
        $writer.Write([uint16]$count)
        for ($i = 0; $i -lt $count; $i++) {
            $bounds = $item.GetValue($faces, @($i)).FaceBox
            $writer.Write([uint16]$bounds.X)
            $writer.Write([uint16]$bounds.Y)
            $writer.Write([uint16]$bounds.Width)
            $writer.Write([uint16]$bounds.Height)
        }
        $writer.Flush()
    } finally {
        $bitmap.Dispose()
    }
} catch {
    exit 1
}
exit 0
