param([string]$Install,[string]$Plan,[string]$OutputDir,[string]$Model,[switch]$VerifyOnly,[switch]$UseExistingPlan)
$ErrorActionPreference='Stop'
$hash=(Get-FileHash (Join-Path $PSScriptRoot 'ColorPlugin.cs')).Hash.Substring(0,12)
$build=Join-Path $PSScriptRoot "bin\$hash"
New-Item -ItemType Directory -Path $build -Force | Out-Null
$plugin=Join-Path $build "ColorPlugin_$hash.dll"
$source=Join-Path $build 'ColorPlugin.cs'
(Get-Content -Raw -Encoding UTF8 (Join-Path $PSScriptRoot 'ColorPlugin.cs')).Replace('"PrefabReview"',('"PrefabReview_'+$hash+'"')) | Set-Content -LiteralPath $source -Encoding UTF8
$compiler='C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$api=Join-Path $Install 'Autodesk.Navisworks.Api.dll'
if(-not (Test-Path -LiteralPath $plugin)) {
    & $compiler /nologo /target:library "/out:$plugin" "/reference:$api" /reference:System.Web.Extensions.dll $source
    if($LASTEXITCODE -ne 0){throw 'Plugin compilation failed'}
}
[Reflection.Assembly]::LoadFrom((Join-Path $Install 'Autodesk.Navisworks.Automation.dll')) | Out-Null
$app=$null
try {
    # Use a private hidden process; never replace the user's current document.
    $app=New-Object Autodesk.Navisworks.Api.Automation.NavisworksApplication
    $app.Visible=$false
    $app.DisableProgress()
    $app.OpenFile($Model)
    $app.AddPluginAssembly($plugin)
    if(-not $VerifyOnly) {
        $settings=Get-Content -Raw -Encoding UTF8 -LiteralPath $Plan | ConvertFrom-Json
        if($settings.options.source_input -and -not $UseExistingPlan) {
            $code=$app.ExecuteAddInPlugin("PrefabReview_$hash.CDXX",[string[]]@($Plan,$OutputDir,'inventory'))
            if($code -ne 0){throw "Identity inventory returned $code"}
            & $settings.options.python $settings.options.correspondence_script --table $settings.options.table --source $settings.options.source_input --inventory (Join-Path $OutputDir 'model_identity_index.json') --plan $Plan --output $OutputDir
            if($LASTEXITCODE -ne 0){throw 'Source/model correspondence failed'}
        }
        $code=$app.ExecuteAddInPlugin("PrefabReview_$hash.CDXX",[string[]]@($Plan,$OutputDir))
        if($code -ne 0){throw "Color plugin returned $code"}
    }
    $app.OpenFile((Join-Path $OutputDir '213-colored.nwd'))
    $code=$app.ExecuteAddInPlugin("PrefabReview_$hash.CDXX",[string[]]@($Plan,$OutputDir,'verify'))
    if($code -ne 0){throw "Color plugin returned $code"}
}
catch { Write-Output $_.Exception.ToString(); throw }
finally { if($null -ne $app){ $app.Dispose() } }
