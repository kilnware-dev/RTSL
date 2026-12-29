using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.ComponentModel.Composition;
using System.Globalization;
using System.Text;
using System.Threading.Tasks;
using Microsoft.VisualStudio.Shell;
using Microsoft.VisualStudio.Text;
using Microsoft.VisualStudio.Text.Classification;
using Microsoft.VisualStudio.Utilities;
using Newtonsoft.Json.Linq;
using StreamJsonRpc;

namespace RTSL.Tools
{
    internal sealed class SemanticPacket
    {
        internal string Fingerprint;
        internal string[] Legend;
        internal int[] Data;
        internal long Version;

        internal static string Hash(string text)
        {
            ulong hash = 14695981039346656037UL;
            unchecked
            {
                foreach (byte value in Encoding.UTF8.GetBytes(text))
                {
                    hash ^= value;
                    hash *= 1099511628211UL;
                }
            }
            return hash.ToString(CultureInfo.InvariantCulture);
        }
    }

    internal sealed class SemanticNotifications
    {
        private static readonly ConcurrentDictionary<string, SemanticPacket> packets =
            new ConcurrentDictionary<string, SemanticPacket>(StringComparer.OrdinalIgnoreCase);
        private static readonly ConcurrentDictionary<string, WeakReference<SemanticClassifier>> listeners =
            new ConcurrentDictionary<string, WeakReference<SemanticClassifier>>(StringComparer.OrdinalIgnoreCase);

        internal static void Register(string path, SemanticClassifier classifier)
        {
            listeners[path] = new WeakReference<SemanticClassifier>(classifier);
            if (packets.TryGetValue(path, out var packet)) classifier.Apply(packet);
        }

        [JsonRpcMethod("rtsl/semanticTokens", UseSingleObjectParameterDeserialization = true)]
        public async Task ReceiveTokensAsync(JObject message)
        {
            if (!Uri.TryCreate(message.Value<string>("uri"), UriKind.Absolute, out var uri) || !uri.IsFile) return;
            var path = uri.LocalPath;
            bool closed = message.Value<bool?>("closed") == true;
            SemanticPacket packet = null;
            if (!closed)
            {
                packet = new SemanticPacket
                {
                    Fingerprint = message.Value<string>("fingerprint"),
                    Legend = message["legend"]?.ToObject<string[]>(),
                    Data = message["tokens"]?["data"]?.ToObject<int[]>(),
                    Version = message.Value<long>("version")
                };
                if (packet.Fingerprint == null || packet.Legend == null || packet.Data == null ||
                    packet.Data.Length % 5 != 0) return;
            }

            await ThreadHelper.JoinableTaskFactory.SwitchToMainThreadAsync();
            if (closed) packets.TryRemove(path, out _);
            else
            {
                if (packets.TryGetValue(path, out var latest) && latest.Version > packet.Version) return;
                packets[path] = packet;
            }
            if (listeners.TryGetValue(path, out var weak))
            {
                if (weak.TryGetTarget(out var classifier)) classifier.Apply(packet);
                else listeners.TryRemove(path, out _);
            }
        }

        internal static void Reset()
        {
            packets.Clear();
            _ = ThreadHelper.JoinableTaskFactory.RunAsync(async () =>
            {
                await ThreadHelper.JoinableTaskFactory.SwitchToMainThreadAsync();
                foreach (var pair in listeners)
                {
                    if (pair.Value.TryGetTarget(out var classifier))
                    {
                        packets.TryGetValue(pair.Key, out var latest);
                        classifier.Apply(latest);
                    }
                    else listeners.TryRemove(pair.Key, out _);
                }
            });
        }
    }

    [Export(typeof(IClassifierProvider)), ContentType("RTSL")]
    internal sealed class SemanticClassifierProvider : IClassifierProvider
    {
        [Import] internal ITextDocumentFactoryService Documents = null;
        [Import] internal IClassificationTypeRegistryService Types = null;

        public IClassifier GetClassifier(ITextBuffer buffer)
        {
            if (!Documents.TryGetTextDocument(buffer, out var document)) return null;
            return buffer.Properties.GetOrCreateSingletonProperty(() =>
                new SemanticClassifier(buffer, document.FilePath, Types));
        }
    }

    internal sealed class SemanticClassifier : IClassifier
    {
        private readonly ITextBuffer buffer;
        private readonly IClassificationTypeRegistryService types;
        private readonly object gate = new object();
        private ITextSnapshot snapshot;
        private ClassificationSpan[] spans = Array.Empty<ClassificationSpan>();
        public event EventHandler<ClassificationChangedEventArgs> ClassificationChanged;

        internal SemanticClassifier(ITextBuffer buffer, string path, IClassificationTypeRegistryService types)
        {
            this.buffer = buffer;
            this.types = types;
            buffer.Changed += (_, e) => Translate(e);
            SemanticNotifications.Register(path, this);
        }

        private void Translate(TextContentChangedEventArgs edit)
        {
            lock (gate)
            {
                var kept = new List<ClassificationSpan>(spans.Length);
                foreach (var old in spans)
                {
                    bool touched = false;
                    if (old.Span.Snapshot == edit.Before)
                        foreach (var change in edit.Changes)
                            if (change.OldPosition <= old.Span.End.Position &&
                                change.OldEnd >= old.Span.Start.Position) { touched = true; break; }
                    if (touched) continue;
                    var next = old.Span.TranslateTo(edit.After, SpanTrackingMode.EdgeExclusive);
                    if (next.Length != 0 && next.GetText() == old.Span.GetText())
                        kept.Add(new ClassificationSpan(next, old.ClassificationType));
                }
                snapshot = edit.After;
                spans = kept.ToArray();
            }
            ClassificationChanged?.Invoke(this,
                new ClassificationChangedEventArgs(new SnapshotSpan(edit.After, 0, edit.After.Length)));
        }

        private IClassificationType TypeFor(string token)
        {
            string classification;
            string fallback;
            switch (token)
            {
                case "controlKeyword": classification = "cppControlKeyword"; fallback = "keyword"; break;
                case "function": classification = "cppFunction"; fallback = "method name"; break;
                case "type": classification = "cppType"; fallback = "class name"; break;
                case "variable": classification = "cppLocalVariable"; fallback = "identifier"; break;
                case "parameter": classification = "cppParameter"; fallback = "identifier"; break;
                case "property": classification = "cppMemberField"; fallback = "identifier"; break;
                case "decorator": classification = fallback = "operator"; break;
                case "keyword": case "number": case "string": case "operator":
                    classification = fallback = token; break;
                default: return null;
            }
            return types.GetClassificationType(classification) ?? types.GetClassificationType(fallback);
        }

        internal void Apply(SemanticPacket packet)
        {
            var current = buffer.CurrentSnapshot;
            if (packet != null && SemanticPacket.Hash(current.GetText()) != packet.Fingerprint) return;

            var result = new List<ClassificationSpan>();
            if (packet != null)
            {
                int line = 0, column = 0;
                for (int i = 0; i < packet.Data.Length; i += 5)
                {
                    int dl = packet.Data[i], dc = packet.Data[i + 1], length = packet.Data[i + 2], kind = packet.Data[i + 3];
                    if (dl < 0 || dc < 0 || length <= 0 || kind < 0 || kind >= packet.Legend.Length ||
                        dl > current.LineCount - 1 - line) return;
                    line += dl;
                    if (dl != 0) column = 0;
                    var textLine = current.GetLineFromLineNumber(line);
                    if (dc > textLine.Length - column) return;
                    column += dc;
                    if (length > textLine.Length - column) return;
                    var classification = TypeFor(packet.Legend[kind]);
                    if (classification != null)
                        result.Add(new ClassificationSpan(
                            new SnapshotSpan(current, textLine.Start.Position + column, length), classification));
                }
            }
            lock (gate)
            {
                if (current != buffer.CurrentSnapshot) return;
                snapshot = current;
                spans = result.ToArray();
            }
            ClassificationChanged?.Invoke(this,
                new ClassificationChangedEventArgs(new SnapshotSpan(current, 0, current.Length)));
        }

        public IList<ClassificationSpan> GetClassificationSpans(SnapshotSpan span)
        {
            lock (gate)
            {
                var result = new List<ClassificationSpan>();
                if (snapshot != span.Snapshot) return result;
                int low = 0, high = spans.Length;
                while (low < high)
                {
                    int middle = low + (high - low) / 2;
                    if (spans[middle].Span.End <= span.Start) low = middle + 1;
                    else high = middle;
                }
                for (int i = low; i < spans.Length && spans[i].Span.Start < span.End; ++i)
                    result.Add(spans[i]);
                return result;
            }
        }
    }
}
