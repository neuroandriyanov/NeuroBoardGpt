param([int]$WindowPid, [string]$ElementId, [string]$Value)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$app = Get-Process -Id $WindowPid
$window = [Windows.Automation.AutomationElement]::FromHandle($app.MainWindowHandle)
$condition = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::AutomationIdProperty, $ElementId)
$element = $window.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
if (-not $element -or -not $element.Current.IsEnabled) { throw "Unavailable test control $ElementId" }
if ($PSBoundParameters.ContainsKey('Value')) {
    $element.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue($Value)
} else {
    $element.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
}
