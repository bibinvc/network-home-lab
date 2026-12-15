# Read connected SMB drive mappings only. Mapping status does not establish access
# rights. Windows disk numbers alone cannot identify the target IQN and LUN.
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')]
    [string]$AliasName
)

$ErrorActionPreference = 'Stop'
$mounts = @(
    foreach ($mapping in (Get-SmbMapping -ErrorAction Stop | Sort-Object LocalPath)) {
        if ($mapping.Status -ne 'OK' -or $mapping.LocalPath -notmatch '^[A-Za-z]:$') {
            continue
        }
        # Accept plain UNC shares only, with no userinfo, URI options or subpath.
        if ($mapping.RemotePath -match '^\\\\([a-z0-9._-]+)\\([^\\/:*?"<>|@#\x00-\x1f]+)\\?$') {
            [ordered]@{
                protocol = 'smb'
                source   = '//' + $Matches[1] + '/' + $Matches[2]
                mount    = $mapping.LocalPath.ToUpperInvariant()
                mode     = 'unknown'
            }
        }
    }
)
[ordered]@{ host = $AliasName; os = 'windows'; mounts = $mounts } | ConvertTo-Json -Depth 4
