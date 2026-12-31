# Read-only BLE helper for the optional Bluetooth plugin (Windows 10/11).
# Uses the built-in Windows PowerShell 5.1 + WinRT; no third-party modules.
# Output is a single base64-encoded UTF-8 JSON line, avoiding console codepage
# issues for non-ASCII device names.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('status', 'scan', 'known', 'inspect')]
    [string] $Action,
    [int] $Seconds = 8,
    [string] $Address = ''
)

$ErrorActionPreference = 'Stop'

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime -ErrorAction Stop
} catch {
    $json = @{ ok = $false; action = $Action; error = @{ code = 'backend_failed'; message = $_.Exception.Message } } | ConvertTo-Json -Depth 6 -Compress
    [Console]::Out.WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
    exit 0
}

function Emit-Result($obj) {
    $json = $obj | ConvertTo-Json -Depth 12 -Compress
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
    [Console]::Out.WriteLine($b64)
}

function Fail($code, $message) {
    Emit-Result ([ordered]@{
        ok = $false
        action = $Action
        error = [ordered]@{ code = $code; message = $message }
    })
    exit 0
}

$script:AsTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object {
        $_.Name -eq 'AsTask' -and
        $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]

function Await($WinRtTask, $ResultType) {
    $asTask = $script:AsTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}

if ($Action -eq 'status') {
    try {
        $radioType = [Windows.Devices.Radios.Radio, Windows.Devices.Radios, ContentType = WindowsRuntime]
        $access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
        $radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
        $bt = @()
        foreach ($r in $radios) {
            if ($r.Kind.ToString() -eq 'Bluetooth') {
                $bt += [ordered]@{ name = $r.Name; state = $r.State.ToString() }
            }
        }
        $onCount = @($bt | Where-Object { $_['state'] -eq 'On' }).Count
        Emit-Result ([ordered]@{
            ok = $true
            action = 'status'
            radio_access = $access.ToString()
            bluetooth_radios = @($bt)
            bluetooth_available = ($onCount -gt 0)
        })
    } catch {
        Fail 'status_failed' $_.Exception.Message
    }
    exit 0
}

if ($Action -eq 'known') {
    try {
        [Windows.Devices.Bluetooth.BluetoothLEDevice, Windows.Devices.Bluetooth, ContentType = WindowsRuntime] | Out-Null
        $selector = [Windows.Devices.Bluetooth.BluetoothLEDevice]::GetDeviceSelectorFromPairingState($false)
        $op = [Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($selector)
        $devices = Await $op ([Windows.Devices.Enumeration.DeviceInformationCollection])
        $items = @()
        foreach ($info in $devices) {
            $items += [ordered]@{
                id = $info.Id
                name = $info.Name
                enabled = [bool]$info.IsEnabled
            }
        }
        Emit-Result ([ordered]@{
            ok = $true
            action = 'known'
            count = $items.Count
            devices = @($items)
        })
    } catch {
        Fail 'known_failed' $_.Exception.Message
    }
    exit 0
}

if ($Action -eq 'inspect') {
    try {
        $hex = ($Address -replace '[^0-9A-Fa-f]', '')
        if ($hex.Length -ne 12) {
            Fail 'invalid_address' 'address must be 6 colon-separated hex octets'
            exit 0
        }
        $addr = [Convert]::ToUInt64($hex, 16)
        [Windows.Devices.Bluetooth.BluetoothLEDevice, Windows.Devices.Bluetooth, ContentType = WindowsRuntime] | Out-Null
        $device = Await ([Windows.Devices.Bluetooth.BluetoothLEDevice]::FromBluetoothAddressAsync($addr)) ([Windows.Devices.Bluetooth.BluetoothLEDevice])
        if ($null -eq $device) {
            Fail 'device_not_found' 'Windows did not return a BLE device for this address'
            exit 0
        }
        $result = [ordered]@{
            ok = $true
            action = 'inspect'
            address = $Address
            name = $device.Name
            connection_status = $device.ConnectionStatus.ToString()
            services = @()
        }
        $svcResult = Await ($device.GetGattServicesAsync([Windows.Devices.Bluetooth.BluetoothCacheMode]::Uncached)) ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattDeviceServicesResult])
        $result['gatt_status'] = $svcResult.Status.ToString()
        if ($svcResult.Status.ToString() -ne 'Success') {
            $result['ok'] = $false
            $result['error'] = @{ code = 'gatt_failed'; message = ('GATT service discovery: ' + $svcResult.Status.ToString()) }
            Emit-Result $result
            exit 0
        }
        $services = @()
        foreach ($svc in $svcResult.Services) {
            $svcObj = [ordered]@{
                uuid = $svc.Uuid.ToString()
                characteristics = @()
            }
            try {
                $charResult = Await ($svc.GetCharacteristicsAsync([Windows.Devices.Bluetooth.BluetoothCacheMode]::Uncached)) ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattCharacteristicsResult])
                if ($charResult.Status.ToString() -eq 'Success') {
                    $chars = @()
                    foreach ($ch in $charResult.Characteristics) {
                        $chars += [ordered]@{
                            uuid = $ch.Uuid.ToString()
                            properties = $ch.CharacteristicProperties.ToString()
                            user_description = $ch.UserDescription
                        }
                    }
                    $svcObj['characteristics'] = @($chars)
                } else {
                    $svcObj['error'] = $charResult.Status.ToString()
                }
            } catch {
                $svcObj['error'] = $_.Exception.Message
            }
            $services += $svcObj
        }
        $result['services'] = @($services)
        $result['service_count'] = $services.Count
        $device.Dispose()
        Emit-Result $result
    } catch {
        Fail 'gatt_failed' $_.Exception.Message
    }
    exit 0
}

if ($Action -eq 'scan') {
    try {
        if ($Seconds -lt 1) { $Seconds = 1 }
        if ($Seconds -gt 60) { $Seconds = 60 }
        [Windows.Devices.Bluetooth.Advertisement.BluetoothLEAdvertisementWatcher, Windows.Devices.Bluetooth, ContentType = WindowsRuntime] | Out-Null
        $watcher = New-Object Windows.Devices.Bluetooth.Advertisement.BluetoothLEAdvertisementWatcher
        $watcher.ScanningMode = [Windows.Devices.Bluetooth.Advertisement.BluetoothLEScanningMode]::Active
        $script:seen = [hashtable]::Synchronized(@{})
        $handler = [Windows.Foundation.TypedEventHandler[Windows.Devices.Bluetooth.Advertisement.BluetoothLEAdvertisementWatcher, Windows.Devices.Bluetooth.Advertisement.BluetoothLEAdvertisementReceivedEventArgs]] {
            param($sender, $args)
            try {
                $mac = ($args.BluetoothAddress).ToString('X12')
                $mac = ($mac -split '(..)' | Where-Object { $_ } | ForEach-Object { $_.ToUpper() }) -join ':'
                $name = ''
                $sections = @()
                foreach ($d in $args.Advertisement.DataSections) {
                    $bytes = [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::ToArray($d.Data)
                    $hex = ($bytes | ForEach-Object { $_.ToString('X2') }) -join ''
                    $sections += [ordered]@{ type = [int]$d.DataType; hex = $hex }
                    if ($d.DataType -eq 0x08 -or $d.DataType -eq 0x09) {
                        try { $name = [Text.Encoding]::UTF8.GetString($bytes) } catch { }
                    }
                }
                if (-not $name -and $args.Advertisement.LocalName) { $name = $args.Advertisement.LocalName }
                $svc = @()
                foreach ($u in $args.Advertisement.ServiceUuids) { $svc += $u.ToString().ToLower() }
                $mfg = @()
                foreach ($m in $args.Advertisement.ManufacturerData) {
                    $bytes = [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::ToArray($m.Data)
                    $hex = ($bytes | ForEach-Object { $_.ToString('X2') }) -join ''
                    $mfg += [ordered]@{ company_id = [int]$m.CompanyId; data_hex = $hex }
                }
                $entry = @{
                    address = $mac
                    address_type = $args.BluetoothAddressType.ToString()
                    name = $name
                    rssi = [int]$args.RawSignalStrengthInDBm
                    seen_count = 1
                    service_uuids = @($svc)
                    manufacturer_data = @($mfg)
                    data_sections = @($sections)
                    advertisement_type = $args.AdvertisementType.ToString()
                }
                if ($script:seen.ContainsKey($args.BluetoothAddress)) {
                    $old = $script:seen[$args.BluetoothAddress]
                    $old['seen_count'] = [int]$old['seen_count'] + 1
                    $old['rssi'] = [int]$args.RawSignalStrengthInDBm
                    if (-not $old['name'] -and $name) { $old['name'] = $name }
                    if ($svc.Count) { $old['service_uuids'] = @($svc) }
                    if ($mfg.Count) { $old['manufacturer_data'] = @($mfg) }
                } else {
                    $script:seen[$args.BluetoothAddress] = $entry
                }
            } catch { }
        }
        $token = $watcher.add_Received($handler)
        $watcher.Start()
        Start-Sleep -Seconds $Seconds
        $watcher.Stop()
        if ($token) { $watcher.remove_Received($token) }
        $devices = @($script:seen.Values)
        Emit-Result ([ordered]@{
            ok = $true
            action = 'scan'
            seconds = $Seconds
            count = $devices.Count
            devices = @($devices)
        })
    } catch {
        Fail 'scan_failed' $_.Exception.Message
    }
    exit 0
}
