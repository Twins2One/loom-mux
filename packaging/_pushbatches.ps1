# 分笔推送 vendor parts（≤48 MB/笔，短路防运营商静默掐断）。游离跑、写日志。
Set-Location 'C:\Users\WIT_User\Documents\deepseek-harness\default-workspace\loom-release'
$MB = 48 * 1MB
$tracked = @(git ls-files vendor/parts)
$parts = @(Get-ChildItem vendor\parts -File | Sort-Object Name | Where-Object { $tracked -notcontains $_.Name })
$batch = @(); $bytes = 0; $n = 3
foreach ($p in $parts) {
    $batch += $p.FullName; $bytes += $p.Length
    if ($bytes -ge $MB) {
        $n++
        git add $batch
        git commit -q -m "vendor parts batch$n"
        git push -q origin HEAD
        "b$n pushed=$LASTEXITCODE left=$($parts.Count - $n)"
        $batch = @(); $bytes = 0
    }
}
if ($batch.Count) {
    $n++
    git add $batch
    git commit -q -m "vendor parts tail$n"
    git push -q origin HEAD
    "tail$n pushed=$LASTEXITCODE"
}
git tag -f v0.9.2-beta
git push -qf origin v0.9.2-beta
"tag=$LASTEXITCODE"
git ls-remote origin refs/heads/main refs/tags/v0.9.2-beta
"DONE"