using RoutePcb.Core;

namespace RoutePcb.Desktop;

public sealed class BoardViewState
{
    public HashSet<string> VisibleLayers { get; } = [];
    public bool Components { get; set; } = true;
    public bool Labels { get; set; } = true;
    public bool Planes { get; set; } = true;
    public bool Keepouts { get; set; } = true;
    public bool Connections { get; set; }
    public bool Grid { get; set; } = true;
    public string? SelectedComponent { get; set; }
    public string? SelectedNet { get; set; }
    public CopperContact? ContactMarker { get; set; }
}
