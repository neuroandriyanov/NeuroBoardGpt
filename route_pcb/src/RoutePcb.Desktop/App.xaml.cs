using System.Windows;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class App : Application
{
    private Mutex? mutex;
    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        string? Arg(string key) { int i = Array.IndexOf(e.Args, key); return i >= 0 && i + 1 < e.Args.Length ? e.Args[i + 1] : null; }
        string pipe = Arg("--pipe") ?? Bridge.PipeName;
        mutex = new Mutex(true, "Local\\" + pipe, out bool first);
        if (!first)
        {
            try
            {
                if (Arg("--dsn") is { } file) await Bridge.CallAsync("pcb_open", new { dsnPath = file, doPath = Arg("--do") }, pipe, 60000);
                else await Bridge.CallAsync("pcb_show", new { }, pipe, 60000);
            }
            catch (OperationCanceledException) { Console.Error.WriteLine("Route PCB занят: повторный запуск завершён без изменения открытой платы."); }
            catch (Exception ex) { MessageBox.Show(ex.Message, "Route PCB"); }
            Shutdown(); return;
        }
        var window = new MainWindow(pipe);
        MainWindow = window; window.Show();
        if (Arg("--dsn") is { } dsn)
        {
            try { await window.OpenBoardAsync(dsn, Arg("--do")); }
            catch (Exception ex) { MessageBox.Show(window, ex.Message, "Route PCB — ошибка открытия", MessageBoxButton.OK, MessageBoxImage.Warning); }
        }
    }
    protected override void OnExit(ExitEventArgs e) { mutex?.Dispose(); base.OnExit(e); }
}
