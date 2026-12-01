using System.Text.Json;
using System.Windows;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

internal sealed record ContactReview(Board Board, int Revision, string? SessionId, ContactAudit Audit);

public partial class MainWindow
{
    private BoardContactsWindow? contactsWindow;
    private (ContactReview Review, CopperContact Contact)? contactSelection;
    private int contactBoardRevision;

    private int ContactRevision => boardEdit?.Revision ?? contactBoardRevision;
    private string? ContactSession => boardEdit?.Id;

    internal async Task<ContactReview> ReadContactsAsync()
    {
        Board source = board ?? throw new InvalidOperationException("Сначала откройте плату.");
        int stamp = ContactRevision;
        string? session = ContactSession;
        Board copy = RoutingCopper.Copy(source);
        ContactAudit audit = await Task.Run(() => CopperContacts.Scan(copy));
        return new(source, stamp, session, audit);
    }

    internal bool ContactReviewCurrent(ContactReview review) =>
        ReferenceEquals(board, review.Board) && review.Revision == ContactRevision && review.SessionId == ContactSession;

    private void RequireCurrent(ContactReview review)
    {
        if (!ContactReviewCurrent(review)) throw new InvalidOperationException("Ревизия примыканий изменилась. Повторите проверку.");
    }

    internal async Task<ContactRepairPlan> PreviewContactAsync(ContactReview review, string id)
    {
        RequireCurrent(review);
        Board copy = RoutingCopper.Copy(review.Board);
        ContactRepairPlan plan = await Task.Run(() => ContactRepair.Preview(copy, id, review.Audit));
        RequireCurrent(review);
        return plan;
    }

    internal void PutContactRepairInDraft(ContactReview review, ContactRepairPlan plan)
    {
        RequireCurrent(review);
        if (!plan.SafeToApply) throw new InvalidOperationException("Сначала проверьте исправление в предпросмотре.");
        if (boardEdit == null) BeginBoardEdit();
        ApplyBoardEdit(plan.Operations);
    }

    internal void SelectContact(ContactReview review, CopperContact? contact)
    {
        if (contact == null || !ContactReviewCurrent(review))
        {
            ClearContactSelection();
            return;
        }
        contactSelection = (review, contact);
        view.ContactMarker = contact;
        Canvas.InvalidateVisual();
        foreach (var layer in layerCanvases) layer.InvalidateVisual();
    }

    internal void ShowContact(ContactReview review, CopperContact contact)
    {
        RequireCurrent(review);
        SelectContact(review, contact);
        ViewTabs.SelectedIndex = 0;
        view.VisibleLayers.Clear();
        view.VisibleLayers.Add(contact.Layer);
        SyncLayerChecks();
        Canvas.SetView(contact.AtMm, 90);
        Redraw();
    }

    private object? SelectedContact()
    {
        if (contactSelection is not { } selection || !ContactReviewCurrent(selection.Review)) return null;
        return new { selection.Review.SessionId, selection.Review.Revision, selection.Contact.Id, selection.Contact.Layer,
            selection.Contact.Net, selection.Contact.WireId, selection.Contact.OtherId, selection.Contact.AtMm };
    }

    private void ClearContactSelection()
    {
        contactSelection = null;
        if (view.ContactMarker == null) return;
        view.ContactMarker = null;
        Canvas.InvalidateVisual();
        foreach (var layer in layerCanvases) layer.InvalidateVisual();
    }

    private void ContactBoardChanged()
    {
        contactBoardRevision++;
        ClearContactSelection();
        contactsWindow?.BoardChanged();
    }

    private void OpenContactsClick(object sender, RoutedEventArgs args)
    {
        try { ShowContactsWindow(); }
        catch (InvalidOperationException error) { StatusText.Text = error.Message; }
    }

    private void ShowContactsWindow()
    {
        if (board == null) throw new InvalidOperationException("Сначала откройте плату.");
        if (contactsWindow == null)
        {
            contactsWindow = new(this) { Owner = this };
            contactsWindow.Closed += (_, _) => { contactsWindow = null; ClearContactSelection(); };
        }
        contactsWindow.Show();
        contactsWindow.Activate();
        _ = contactsWindow.RefreshAsync();
    }

    private async Task<object> ContactToolAsync(string name, JsonElement args)
    {
        string? Text(string field) => args.TryGetProperty(field, out var value) && value.ValueKind != JsonValueKind.Null
            ? value.GetString() : null;
        if (name == "pcb_preview_contact_repair")
        {
            string? session = Text("sessionId");
            int expected = args.GetProperty("expectedRevision").GetInt32();
            if (session != ContactSession || expected != ContactRevision)
                throw new InvalidOperationException("Сеанс или ревизия изменились. Повторите pcb_check_contacts.");
            string id = Text("contactId") ?? throw new ArgumentException("Укажите contactId.");
            ContactReview snapshot = await ReadContactsAsync();
            ContactRepairPlan plan = await PreviewContactAsync(snapshot, id);
            var operations = plan.Operations.Select(edit => new { edit.Operation, edit.Id, edit.Points }).ToArray();
            return new { snapshot.SessionId, snapshot.Revision, plan.State, plan.Contact, plan.Strategy,
                plan.SafeToApply, operations, plan.Validation };
        }

        string? layer = Text("layer"), kind = Text("kind");
        int offset = args.TryGetProperty("offset", out var o) ? o.GetInt32() : 0;
        int limit = args.TryGetProperty("limit", out var l) ? l.GetInt32() : 100;
        if (offset < 0 || limit is < 1 or > 500 || kind is not (null or "pad" or "via" or "wire"))
            throw new ArgumentException("Укажите offset от 0, limit от 1 до 500 и тип pad, via или wire.");
        ContactReview review = await ReadContactsAsync();
        RequireCurrent(review);
        ContactAudit audit = review.Audit;
        if (layer != null && !audit.Layers.ContainsKey(layer)) throw new ArgumentException("Неизвестный слой " + layer);
        var defects = audit.Entries.Where(row => row.IsDefect && (layer == null || row.Layer == layer) &&
                                         (kind == null || row.Kind == kind)).ToArray();
        int? nextOffset = (long)offset + limit < defects.Length ? offset + limit : null;
        return new { review.SessionId, review.Revision, audit.Thresholds, audit.Objects, audit.Counts, audit.Layers,
            total = defects.Length, items = defects.Skip(offset).Take(limit).ToArray(), nextOffset };
    }
}
