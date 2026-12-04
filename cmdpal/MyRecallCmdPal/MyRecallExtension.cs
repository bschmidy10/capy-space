// MyRecall Command Palette extension: "Ask Capy" as a page and as a fallback for anything you type.
// Every command just opens a myrecall: link, which MyRecall's launcher (app\launch.py) turns into a question in the
// MyRecall window - so all the AI stays inside MyRecall on this PC.
using System;
using System.Runtime.InteropServices;
using System.Threading;
using Microsoft.CommandPalette.Extensions;
using Microsoft.CommandPalette.Extensions.Toolkit;

namespace MyRecallCmdPal;

[Guid("01A21B7B-0359-75AF-9F2E-438A551A4B14")]
public sealed partial class MyRecallExtension : IExtension, IDisposable
{
    private readonly ManualResetEvent _disposed;
    private readonly MyRecallCommandsProvider _provider = new();

    public MyRecallExtension(ManualResetEvent disposed) => _disposed = disposed;

    public object? GetProvider(ProviderType providerType) => providerType switch
    {
        ProviderType.Commands => _provider,
        _ => null,
    };

    public void Dispose() => _disposed.Set();
}

internal static class Links
{
    public static string Ask(string q) => "myrecall:" + Uri.EscapeDataString(q.Trim());
}

public partial class MyRecallCommandsProvider : CommandProvider
{
    private readonly ICommandItem[] _commands;
    private readonly IFallbackCommandItem[] _fallbacks;

    public MyRecallCommandsProvider()
    {
        DisplayName = "Capy Space";
        Icon = IconHelpers.FromRelativePath("Assets\\StoreLogo.png");
        _commands =
        [
            new CommandItem(new AskPage()) { Title = "Ask Capy", Subtitle = "Capy, your on-device helper: files, history, meetings, live info" },
            new CommandItem(new OpenUrlCommand("myrecall:") { Name = "Open" }) { Title = "Open Capy Space", Icon = Icon },
        ];
        _fallbacks = [new AskFallback()];
    }

    public override ICommandItem[] TopLevelCommands() => _commands;

    public override IFallbackCommandItem[] FallbackCommands() => _fallbacks;
}

/// <summary>Shown under whatever you type in Command Palette: "Ask Capy: …".</summary>
internal sealed partial class AskFallback : FallbackCommandItem
{
    private readonly OpenUrlCommand _cmd = new("myrecall:") { Name = "Ask Capy" };

    public AskFallback()
        : base(new NoOpCommand(), "Ask Capy", "myrecall.ask.fallback")
    {
        Icon = IconHelpers.FromRelativePath("Assets\\StoreLogo.png");
        Title = string.Empty;
    }

    public override void UpdateQuery(string query)
    {
        if (string.IsNullOrWhiteSpace(query))
        {
            Title = string.Empty;
            Command = new NoOpCommand();
            return;
        }

        Title = $"Ask Capy: {query}";
        Subtitle = "Capy Space answers on this PC";
        Command = new OpenUrlCommand(Links.Ask(query)) { Name = "Ask Capy" };
    }
}

/// <summary>A page where the question you type becomes a list of ways to ask MyRecall.</summary>
internal sealed partial class AskPage : DynamicListPage
{
    public AskPage()
    {
        Icon = IconHelpers.FromRelativePath("Assets\\StoreLogo.png");
        Title = "Ask Capy";
        Name = "Ask";
        PlaceholderText = "Ask anything, find a file, ask about your meetings…";
    }

    public override void UpdateSearchText(string oldSearch, string newSearch) => RaiseItemsChanged();

    public override IListItem[] GetItems()
    {
        var q = SearchText?.Trim() ?? string.Empty;
        if (q.Length == 0)
        {
            return
            [
                new ListItem(new OpenUrlCommand("myrecall:") { Name = "Open" }) { Title = "Open Capy Space", Subtitle = "Or type a question above" },
            ];
        }

        return
        [
            new ListItem(new OpenUrlCommand(Links.Ask(q)) { Name = "Ask" }) { Title = q, Subtitle = "Ask Capy (picks chat, files, history, meetings or live info)" },
            new ListItem(new OpenUrlCommand(Links.Ask("Find files: " + q)) { Name = "Find" }) { Title = "Find files: " + q, Subtitle = "Search your documents and photos by meaning" },
            new ListItem(new OpenUrlCommand(Links.Ask("What did I see about " + q + "?")) { Name = "Recall" }) { Title = "Screen history: " + q, Subtitle = "What you saw on screen" },
            new ListItem(new OpenUrlCommand(Links.Ask("Think hard: " + q)) { Name = "Deep think" }) { Title = "Deep think: " + q, Subtitle = "Inkling 2 Mini, slower but much smarter" },
        ];
    }
}
