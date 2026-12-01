using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace RoutePcb.Core;

public static class Bridge
{
    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web) { WriteIndented = false };
    public static string PipeName { get; } = PipeNameFor(AppContext.BaseDirectory);

    public static string PipeNameFor(string applicationDirectory)
    {
        string directory = Path.TrimEndingDirectorySeparator(applicationDirectory).ToUpperInvariant();
        string identity = $"{Environment.UserDomainName}\\{Environment.UserName}|{directory}";
        return "RoutePcb-" + Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(identity)))[..24];
    }

    public static string Encode(object value) => JsonSerializer.Serialize(value, Json);
    public static async Task<JsonElement> CallAsync(string name, object args, string? pipe = null, int timeout = 5000)
    {
        using var cancellation = new CancellationTokenSource(timeout);
        using var client = new NamedPipeClientStream(".", pipe ?? PipeName, PipeDirection.InOut, PipeOptions.Asynchronous);
        await client.ConnectAsync(cancellation.Token);
        using var reader = new StreamReader(client, new UTF8Encoding(false), leaveOpen: true);
        using var writer = new StreamWriter(client, new UTF8Encoding(false), leaveOpen: true) { AutoFlush = true };
        await writer.WriteLineAsync(Encode(new { name, arguments = args }).AsMemory(), cancellation.Token);
        string? response = await reader.ReadLineAsync(cancellation.Token);
        if (response == null) throw new IOException("Приложение закрыло соединение.");
        return JsonSerializer.Deserialize<JsonElement>(response, Json);
    }
}
