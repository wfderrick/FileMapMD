using System;
using System.IO;
using System.Net.Http;
using System.Net.Http.Json;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading.Tasks;

namespace Sitefile;

internal static class Catalog
{
    public sealed record Drawing(long Id, [property: JsonPropertyName("version_id")] long Version,
        string Title, string Filename, [property: JsonPropertyName("source_path")] string Path,
        [property: JsonPropertyName("project_number")] string Job, string Address)
    {
        public override string ToString() => Filename;
    }
    public sealed record Results(int Total, Drawing[] Items);
    public sealed record Original(string Path);
    static readonly HttpClient Client = new(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false })
    {
        BaseAddress = new Uri("http://127.0.0.1:8765/api/"), Timeout = TimeSpan.FromSeconds(15)
    };

    public static Task<Results> Search(string terms) =>
        Client.GetFromJsonAsync<Results>("documents?drawings=1&storage=link&limit=60&q="
            + Uri.EscapeDataString(terms.Trim()));

    public static async Task<string> GetOriginal(Drawing d)
    {
        // Sitefile only accepts fixed-length request bodies.
        using var message = new HttpRequestMessage(HttpMethod.Post, "cad/path");
        message.Headers.Add("X-Sitefile", "1");
        var payload = JsonSerializer.Serialize(new { document_id = d.Id, version_id = d.Version });
        message.Content = new StringContent(payload, Encoding.UTF8, "application/json");
        using var response = await Client.SendAsync(message);
        response.EnsureSuccessStatusCode();
        var file = (await response.Content.ReadFromJsonAsync<Original>()).Path;
        var ext = Path.GetExtension(file).ToLowerInvariant();
        if (!Path.IsPathFullyQualified(file) || file != d.Path || (ext != ".dwg" && ext != ".dxf"))
            throw new InvalidDataException();
        return file;
    }
}
