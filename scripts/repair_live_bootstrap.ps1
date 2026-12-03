param([Parameter(Mandatory=$true)][string]$Path)
$ErrorActionPreference = 'Stop'
$file = [IO.File]::OpenRead($Path)
try {
    $gzip = New-Object IO.Compression.GZipStream($file, [IO.Compression.CompressionMode]::Decompress)
    $reader = New-Object IO.StreamReader($gzip, [Text.Encoding]::UTF8)
    try { $html = $reader.ReadToEnd() } finally { $reader.Dispose() }
} finally { $file.Dispose() }
$needle = '  const app = document.getElementById("app"), s = document.createElement("script");'
$guard = '  if (document.readyState === "loading") await new Promise(resolve => document.addEventListener("DOMContentLoaded", resolve, {once:true}));'
if ($html.Contains($needle) -and -not $html.Contains($guard)) {
    $html = $html.Replace($needle, $guard + "`n" + $needle)
    $file = [IO.File]::Create($Path)
    try {
        $gzip = New-Object IO.Compression.GZipStream($file, [IO.Compression.CompressionMode]::Compress)
        $writer = New-Object IO.StreamWriter($gzip, (New-Object Text.UTF8Encoding($false)))
        try { $writer.Write($html) } finally { $writer.Dispose() }
    } finally { $file.Dispose() }
    Write-Output 'Fixed published dashboard startup order.'
}
