using System;
using System.Collections.Generic;
using System.ComponentModel.Composition;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.VisualStudio.LanguageServer.Client;
using Microsoft.VisualStudio.Threading;
using Microsoft.VisualStudio.Utilities;
using StreamJsonRpc;

namespace RTSL.Tools
{
    internal static class ContentTypes
    {
        [Export(typeof(ContentTypeDefinition))]
        [Name("RTSL")]
        [BaseDefinition(CodeRemoteContentDefinition.CodeRemoteContentTypeName)]
        internal static ContentTypeDefinition RTSL;

        [Export(typeof(FileExtensionToContentTypeDefinition))]
        [ContentType("RTSL")]
        [FileExtension(".rtsl")]
        internal static FileExtensionToContentTypeDefinition Extension;
    }

    [Export(typeof(ILanguageClient))]
    [ContentType("RTSL")]
    public sealed class LanguageClient : ILanguageClient, ILanguageClientCustomMessage2, IDisposable
    {
        private readonly object gate = new object();
        private Process process;

        public string Name => "RTSL Language Services";
        public IEnumerable<string> ConfigurationSections => null;
        public object InitializationOptions => new { rtslVisualStudio = true };
        public IEnumerable<string> FilesToWatch => null;
        public bool ShowNotificationOnInitializeFailed => true;
        public event AsyncEventHandler<EventArgs> StartAsync;
        public event AsyncEventHandler<EventArgs> StopAsync;
        public object CustomMessageTarget { get; } = new SemanticNotifications();
        public object MiddleLayer => null;

        internal static string FindServer()
        {
            foreach (var directory in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator))
            {
                var path = directory.Trim().Trim('"');
                // Ignore drive-relative and root-relative entries, as well as
                // empty entries; never search the active document directory.
                if (path.Length < 3 || !(path[1] == ':' && (path[2] == '\\' || path[2] == '/') ||
                    path.StartsWith(@"\\", StringComparison.Ordinal))) continue;

                try
                {
                    var candidate = Path.GetFullPath(Path.Combine(path, "rtsl-lsp.exe"));
                    if (File.Exists(candidate)) return candidate;
                }
                catch (Exception ex) when (ex is ArgumentException || ex is NotSupportedException || ex is IOException)
                {
                    Trace.WriteLine(ex.Message, "RTSL");
                }
            }
            throw new FileNotFoundException("rtsl-lsp.exe was not found on PATH. Install the RTSL language server and restart Visual Studio.");
        }

        public async Task OnLoadedAsync()
        {
            if (StartAsync != null) await StartAsync.InvokeAsync(this, EventArgs.Empty);
        }

        public Task<Connection> ActivateAsync(CancellationToken cancellationToken)
        {
            cancellationToken.ThrowIfCancellationRequested();
            lock (gate)
            {
                Stop(process);
                SemanticNotifications.Reset();
                var executable = FindServer();
                var next = new Process
                {
                    StartInfo = new ProcessStartInfo
                    {
                        FileName = executable,
                        WorkingDirectory = Path.GetDirectoryName(executable),
                        UseShellExecute = false,
                        CreateNoWindow = true,
                        RedirectStandardInput = true,
                        RedirectStandardOutput = true,
                        RedirectStandardError = true
                    }
                };
                try
                {
                    if (!next.Start())
                        throw new InvalidOperationException("The RTSL language server could not start.");
                    process = next;
                    // Drain stderr, never mixing it with the JSON-RPC stdout stream.
                    next.ErrorDataReceived += (_, args) =>
                    {
                        if (args.Data != null) Trace.WriteLine(args.Data, "RTSL");
                    };
                    next.BeginErrorReadLine();
                    cancellationToken.ThrowIfCancellationRequested();
                    return Task.FromResult(new Connection(next.StandardOutput.BaseStream, next.StandardInput.BaseStream));
                }
                catch
                {
                    if (ReferenceEquals(process, next)) Stop(next);
                    else next.Dispose();
                    throw;
                }
            }
        }

        public Task AttachForCustomMessageAsync(JsonRpc connection)
        {
            Process attached;
            lock (gate) attached = process;
            connection.Disconnected += (_, __) =>
            {
                lock (gate)
                {
                    if (ReferenceEquals(process, attached))
                    {
                        Stop(attached);
                        SemanticNotifications.Reset();
                    }
                }
            };
            return Task.CompletedTask;
        }

        public Task OnServerInitializedAsync() => Task.CompletedTask;

        public Task OnServerInitializeFailedAsync(Exception exception)
        {
            Dispose();
            return Task.CompletedTask;
        }

        public Task<InitializationFailureContext> OnServerInitializeFailedAsync(ILanguageClientInitializationInfo initializationState)
        {
            Dispose();
            return Task.FromResult(new InitializationFailureContext
            {
                FailureMessage = "Could not start the RTSL language server. " +
                    (initializationState?.InitializationException?.Message ?? "")
            });
        }

        // VS normally sends shutdown/exit first. EOF is also a server exit
        // path; kill only an orphan that does not respond to closed input.
        private void Stop(Process target)
        {
            if (target == null || !ReferenceEquals(process, target)) return;
            process = null;
            try
            {
                try { target.StandardInput.Close(); }
                catch (Exception ex) when (ex is IOException || ex is InvalidOperationException) { }
                if (!target.WaitForExit(500))
                {
                    target.Kill();
                    target.WaitForExit(500);
                }
            }
            catch (Exception ex) when (ex is InvalidOperationException || ex is System.ComponentModel.Win32Exception)
            {
                Trace.WriteLine(ex.Message, "RTSL");
            }
            finally
            {
                target.Dispose();
            }
        }

        public void Dispose()
        {
            lock (gate)
            {
                Stop(process);
                SemanticNotifications.Reset();
            }
        }
    }
}
