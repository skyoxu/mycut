# Pass URLs, share messages and prompts as separate arguments, without cmd.exe expansion.
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$entry = Join-Path $PSScriptRoot 'mycut.py'
if ($args.Count -and $args[0] -in @('start','test')) {
    & (Join-Path $PSScriptRoot 'mycut.cmd') $args[0]
    exit $LASTEXITCODE
}
$previous = $env:Path
try {
    $env:Path = "$PSScriptRoot\.venv\Scripts;$PSScriptRoot\tools;$PSScriptRoot\.venv\Lib\site-packages\static_ffmpeg\bin\win32;$previous"
    & $python -X utf8 $entry @args
    $code = $LASTEXITCODE
} finally {
    $env:Path = $previous
}
exit $code
