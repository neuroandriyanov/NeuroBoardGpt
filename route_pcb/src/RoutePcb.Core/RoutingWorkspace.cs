namespace RoutePcb.Core;

// Routing rows own newly added copper; the baseline also owns imported and
// explicitly saved partial copper. A board edit must preserve that split for
// every unaffected net, including completed nets that still have baseline copper.
public static class RoutingWorkspace
{
    public static Board RebaseAfterEdit(Board committed, Board previousBase,
        IReadOnlyList<NetRouteEstimate> rows, IReadOnlySet<string> affected)
    {
        var result = RoutingCopper.Copy(committed);
        var complete = rows.Where(r => r.Committed).Select(r => r.Net).ToHashSet();
        result.Shapes.RemoveAll(s => BoardEditing.IsCopper(s) && s.Net != null && complete.Contains(s.Net));
        result.Shapes.AddRange(previousBase.Shapes.Where(s => BoardEditing.IsCopper(s) && s.Net != null &&
            complete.Contains(s.Net) && !affected.Contains(s.Net)));
        BoardEditing.Recount(result);
        return result;
    }
}
