using System.Text;

namespace RoutePcb.Core;

// Preserve the complete syntax tree for later routing and lossless source access.
public sealed record SNode(string? Atom, List<SNode> Children)
{
    public string Head => Children.FirstOrDefault()?.Atom ?? "";
    public string[] Values => Children.Skip(1).Where(n => n.Atom != null).Select(n => n.Atom!).ToArray();
    public IEnumerable<SNode> Nodes(string head) => Children.Where(n => n.Atom == null && n.Head.Equals(head, StringComparison.OrdinalIgnoreCase));
    public SNode? Node(string head) => Nodes(head).FirstOrDefault();
    public string Value(int index, string fallback = "") => Values.ElementAtOrDefault(index) ?? fallback;
}

public static class SExpression
{
    public static SNode Parse(string text)
    {
        if (text.Length > 64 * 1024 * 1024) throw new FormatException("Файл превышает 64 МБ.");
        var root = new SNode(null, []);
        var stack = new Stack<SNode>();
        stack.Push(root);
        int i = 0, line = 1;
        while (i < text.Length)
        {
            char c = text[i++];
            if (c == '\n') line++;
            if (char.IsWhiteSpace(c) || c == '\uFEFF') continue;
            if (c is '#' or ';') { while (i < text.Length && text[i] != '\n') i++; continue; }
            if (c == '(')
            {
                if (stack.Count > 256) throw new FormatException($"Слишком глубокая вложенность, строка {line}.");
                var node = new SNode(null, []);
                stack.Peek().Children.Add(node); stack.Push(node); continue;
            }
            if (c == ')')
            {
                if (stack.Count == 1) throw new FormatException($"Лишняя закрывающая скобка, строка {line}.");
                stack.Pop(); continue;
            }
            var token = new StringBuilder();
            if ((c is '\'' or '"') && stack.Peek().Head != "string_quote")
            {
                bool closed = false;
                while (i < text.Length)
                {
                    char next = text[i++];
                    if (next == '\n') line++;
                    if (next == c) { closed = true; break; }
                    if (next == '\\' && i < text.Length && (text[i] == c || text[i] == '\\')) next = text[i++];
                    token.Append(next);
                }
                if (!closed) throw new FormatException($"Незакрытая строка, строка {line}.");
            }
            else
            {
                token.Append(c);
                while (i < text.Length && !char.IsWhiteSpace(text[i]) && text[i] is not '(' and not ')') token.Append(text[i++]);
            }
            stack.Peek().Children.Add(new SNode(token.ToString(), []));
        }
        if (stack.Count != 1) throw new FormatException("Незакрытая скобка в конце файла.");
        if (root.Children.Count != 1 || root.Children[0].Atom != null) throw new FormatException("Ожидается одно корневое выражение.");
        return root.Children[0];
    }
}
