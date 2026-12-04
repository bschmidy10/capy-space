using System.Text.Json;
using Microsoft.Web.WebView2.Core;

namespace MyRecallOverlay;

sealed class HubOrigin
{
    public int Port { get; }
    readonly string prefix;

    HubOrigin(int port)
    {
        Port = port;
        prefix = $"http://127.0.0.1:{port}/";
    }

    // The launcher supplies a URL containing a token. Its authority must match
    // the independently configured port before it is passed to WebView2.
    public static HubOrigin? FromConfig(string path)
    {
        const int defaultPort = 18200;
        try
        {
            using var file = File.OpenRead(path);
            using var doc = JsonDocument.Parse(file);
            if (doc.RootElement.ValueKind != JsonValueKind.Object) return null;
            if (!doc.RootElement.TryGetProperty("web_port", out var value)) return new(defaultPort);
            return value.ValueKind == JsonValueKind.Number && value.TryGetInt32(out var port)
                && port is >= 1 and <= 65535 ? new(port) : null;
        }
        catch (FileNotFoundException) { return new(defaultPort); }
        catch (IOException) { return null; }
        catch (UnauthorizedAccessException) { return null; }
        catch (JsonException) { return null; }
    }

    public bool Contains(string? url) => url != null &&
        (url.StartsWith(prefix, StringComparison.OrdinalIgnoreCase) ||
         (Port == 80 && url.StartsWith("http://127.0.0.1/", StringComparison.OrdinalIgnoreCase)));

    public bool IsHubPage(string? url) =>
        Contains(url) && Uri.TryCreate(url, UriKind.Absolute, out var u) && u.AbsolutePath == "/";

    public Uri? Startup(string? url)
    {
        if (!IsHubPage(url) || !Uri.IsWellFormedUriString(url, UriKind.Absolute)) return null;
        var u = new UriBuilder(url!);
        u.Query = u.Uri.Query.TrimStart('?') is { Length: > 0 } q
            ? q + "&overlay=1&view=home" : "overlay=1&view=home";
        return u.Uri;
    }

    public bool AllowsResource(string url, CoreWebView2WebResourceContext context)
    {
        if (Contains(url)) return true;
        if (context == CoreWebView2WebResourceContext.Image &&
            url.StartsWith("data:image/", StringComparison.OrdinalIgnoreCase)) return true;
        // The hub also plays speech from a locally created audio blob.
        return context is CoreWebView2WebResourceContext.Image or CoreWebView2WebResourceContext.Media
            && url.StartsWith("blob:", StringComparison.OrdinalIgnoreCase) && Contains(url[5..]);
    }

    public bool IsLightboxImage(string url) =>
        Contains(url) && Uri.TryCreate(url, UriKind.Absolute, out var u) &&
        System.Text.RegularExpressions.Regex.IsMatch(u.AbsolutePath,
            @"\A(?:/api/create/img/[\w.\-]+\.png|/api/edit/[0-9a-f]{16}/(?:image|original)\.png|/api/upscale/[0-9a-f]{16}\.png|/api/files/thumb/[0-9]+|/img/[0-9]+(?:_t)?)\z");
}
