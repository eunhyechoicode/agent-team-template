# Windows 호스트에서 Hyper-V VM을 체크포인트로 되돌려 띄웁니다. 실제로 돌려 보지 않은 예시입니다. 사용법: hyperv_vm.ps1 up|down <이름>
# lab-windows VM을 미리 만들고, OpenSSH, Python, Node.js, Git을 넣은 뒤 clean 체크포인트를 만듭니다. 한 번에 VM 1개만 씁니다.
param([string]$Action, [string]$Name)
$vm = 'lab-windows'
if ($Action -eq 'up') {
  Restore-VMCheckpoint -VMName $vm -Name clean -Confirm:$false
  Start-VM -Name $vm
  do { Start-Sleep 3; $ip = (Get-VMNetworkAdapter -VMName $vm).IPAddresses | Where-Object { $_ -match '^\d+\.' } | Select-Object -First 1 } until ($ip)
  Write-Output "lab@$ip"
} else {
  Stop-VM -Name $vm -TurnOff -Force
}
