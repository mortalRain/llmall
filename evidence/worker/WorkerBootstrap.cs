using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32.SafeHandles;

namespace Llmall.Worker
{
    public sealed class WorkerBootstrap
    {
        private const string Root = @"C:\Program Files\llmall-worker";
        private const string ProgramFiles = @"C:\Program Files";
        private const string Baseline = "ec1d38f7913fa1631c8d31d3ef8e8aaae1c708b8";
        private const string OwnerRightsSid = "S-1-3-4";
        private const uint ReadAttributes = 0x80, ReadControl = 0x20000, GenericRead = 0x80000000;
        private const uint ShareRead = 1, ShareAll = 7, OpenExisting = 3, OpenFlags = 0x02200000;
        private const uint DirectoryAttribute = 0x10, ReparseAttribute = 0x400;
        private const uint AncestorMutation = 0xD0150, FileMutation = 0xD0116;
        private const uint DirectoryMutation = FileMutation | 0x40;
        private const int MaxRuntimeFileBytes = 64 * 1024 * 1024;
        private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);
        private static readonly HashSet<string> TrustWriters = new HashSet<string>(StringComparer.Ordinal) {
            "S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
        };

        private static readonly string[] RequiredRootFiles = {
            "Launch-Worker.ps1", "worker-launch-policy.json", "WorkerBootstrap.cs",
            "worker-runtime-pin.json", "worker-runtime-manifest.json"
        };
        private static readonly string[] OptionalRootFiles = Array.Empty<string>();
        private static readonly HashSet<string> ApplicationFiles = new HashSet<string>(StringComparer.Ordinal) {
            "app/merchant_slice/__init__.py", "app/merchant_slice/model_provider.py",
            "app/merchant_slice/question_scope.py", "app/merchant_slice/reasoning.py",
            "app/merchant_slice/worker.py"
        };

        private const string Py314Version = "3.14.10";
        private const string Py314Source = "CPYTHON_ORG_3.14.10_WORKER_WIN_AMD64";
        private const string Py314Archive = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159";
        private const string Py314Inventory = "b48ea1d734967a29d50a32a9fe65410466faac0617721a7687f225203b2923d4";
        private const string Py314Tail = "},\"runtimeArchiveSha256\":\"" + Py314Archive +
            "\",\"runtimeSource\":\"" + Py314Source + "\",\"version\":2}";
        private const string WorkerDependencyInventory = "c3748a05586033303ed662fbe2f273fa207cfea099146f871d34e4ad881a900f";

        private static readonly Regex HeadPattern = Pattern(@"\A[0-9a-f]{40}\z");
        private static readonly Regex DigestPattern = Pattern(@"\A[0-9a-f]{64}\z");
        private static readonly Regex PinPattern = Pattern("\\A\\{\"candidateHead\":\"([0-9a-f]{40})\",\"manifestSha256\":\"([0-9a-f]{64})\"\\}\\z");
        private const string LaunchPolicy = "{\"contractVersion\":1,\"environment\":\"WORKER_MOCK_ONLY_V1\",\"protocol\":\"STDIN_STDOUT\"}";
        private static readonly Regex ManifestPrefix = Pattern("\\A\\{\"baselineHead\":\"" + Baseline + "\",\"candidateHead\":\"([0-9a-f]{40})\",\"files\":\\{");
        private static readonly Regex ManifestRecord = Pattern("\\G\"([A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)*)\":\\{\"bytes\":(0|[1-9][0-9]{0,8}),\"sha256\":\"([0-9a-f]{64})\"\\}(,?)");
        private static readonly Regex DevicePattern = Pattern(@"\A(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|\z)");

        public static Lease OpenFixed()
        {
            return Verify(Root, null, null, TrustWriters, false);
        }

        public static void AssertProgramFilesParent()
        {
            using (var guard = new Lease(ProgramFiles, TrustWriters))
            {
                HoldProgramFiles(guard, TrustWriters);
                guard.Revalidate();
            }
        }

        // The production caller always uses the fixed writers and guards the system ancestors.
        private static Lease Verify(string root, string expectedHead, string expectedHash, HashSet<string> writers, bool synthetic)
        {
            var lease = new Lease(FullLocalPath(root), writers);
            try
            {
                if (synthetic)
                    RequireNtfs(Path.GetPathRoot(lease.RootPath));
                else
                    HoldProgramFiles(lease, writers);
                Hold(lease, lease.RootPath, true, false, writers, DirectoryMutation, true);
                string[] rootNames = Names(lease.RootPath);
                var required = new HashSet<string>(RequiredRootFiles, StringComparer.Ordinal) { "runtime" };
                var allowed = new HashSet<string>(required, StringComparer.Ordinal);
                allowed.UnionWith(OptionalRootFiles);
                RequireInventory(lease.RootPath, rootNames, required, allowed, "TRUST_INVENTORY_MISMATCH");
                lease.Inventories.Add(lease.RootPath, rootNames);

                var controls = new Dictionary<string, HeldPath>(StringComparer.Ordinal);
                foreach (string name in rootNames)
                {
                    if (name == "runtime")
                        continue;
                    bool readData = name == "Launch-Worker.ps1" || name == "worker-launch-policy.json" ||
                        name == "WorkerBootstrap.cs" || name == "worker-runtime-pin.json" || name == "worker-runtime-manifest.json";
                    controls.Add(name, Hold(lease, Path.Combine(lease.RootPath, name), false, readData, writers, FileMutation, true));
                }
                Match pin = PinPattern.Match(Decode(ReadSmall(controls["worker-runtime-pin.json"], 2048), "RUNTIME_PIN_INVALID"));
                if (!pin.Success || pin.Groups[1].Value == Baseline)
                    throw Refuse("RUNTIME_PIN_INVALID");
                lease.CandidateHead = pin.Groups[1].Value;
                lease.ManifestSha256 = pin.Groups[2].Value;
                if ((!String.IsNullOrEmpty(expectedHead) || !String.IsNullOrEmpty(expectedHash)) &&
                    (lease.CandidateHead != expectedHead || lease.ManifestSha256 != expectedHash))
                    throw Refuse("REVIEW_IDENTITY_MISMATCH");

                byte[] manifest = ReadSmall(controls["worker-runtime-manifest.json"], 2000000);
                if (Hash(manifest) != lease.ManifestSha256)
                    throw Refuse("RUNTIME_MANIFEST_HASH_MISMATCH");
                var files = ParseManifest(manifest, lease.CandidateHead, out string runtimeVersion);
                lease.RuntimeVersion = runtimeVersion;
                var tree = new InventoryNode("");
                foreach (var file in files)
                    AddRecord(tree, file.Key, file.Value);
                lease.FileCount = files.Count;
                lease.LauncherSha256 = Hash(ReadSmall(controls["Launch-Worker.ps1"], 262144));
                lease.VerifierSha256 = Hash(ReadSmall(controls["worker-launch-policy.json"], 262144));
                lease.HelperSha256 = Hash(ReadSmall(controls["WorkerBootstrap.cs"], 262144));
                if (lease.VerifierSha256 != Hash(Utf8.GetBytes(LaunchPolicy)))
                    throw Refuse("WORKER_LAUNCH_POLICY_INVALID");
                VerifyTree(lease, Path.Combine(lease.RootPath, "runtime"), tree, writers);
                lease.Revalidate();
                return lease;
            }
            catch
            {
                lease.Dispose();
                throw;
            }
        }

        private static Dictionary<string, Digest> ParseManifest(byte[] raw, string candidateHead, out string runtimeVersion)
        {
            string text = Decode(raw, "RUNTIME_MANIFEST_INVALID");
            Match prefix = ManifestPrefix.Match(text);
            if (!prefix.Success)
                throw Refuse("RUNTIME_MANIFEST_INVALID");
            if (prefix.Groups[1].Value != candidateHead)
                throw Refuse("RUNTIME_MANIFEST_HEAD_MISMATCH");
            int position = prefix.Length;
            string previous = "";
            var records = new Dictionary<string, Digest>(StringComparer.Ordinal);
            var distinct = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var suppliedApp = new HashSet<string>(StringComparer.Ordinal);
            while (true)
            {
                Match entry = ManifestRecord.Match(text, position);
                if (!entry.Success)
                    throw Refuse("RUNTIME_MANIFEST_INVALID");
                string path = entry.Groups[1].Value;
                int size = Int32.Parse(entry.Groups[2].Value, System.Globalization.CultureInfo.InvariantCulture);
                if ((!path.StartsWith("app/", StringComparison.Ordinal) && !path.StartsWith("python/", StringComparison.Ordinal) && !path.StartsWith("deps/", StringComparison.Ordinal)) ||
                    (path.Contains("+") && !path.StartsWith("deps/tzdata/zoneinfo/", StringComparison.Ordinal)) ||
                    path.EndsWith(".pyc", StringComparison.OrdinalIgnoreCase) ||
                    StringComparer.Ordinal.Compare(previous, path) >= 0 || !distinct.Add(path) || size > MaxRuntimeFileBytes)
                    throw Refuse("RUNTIME_MANIFEST_INVALID", path);
                foreach (string part in path.Split('/'))
                {
                    if (part.EndsWith(".", StringComparison.Ordinal) ||
                        String.Equals(part, "__pycache__", StringComparison.OrdinalIgnoreCase) ||
                        DevicePattern.IsMatch(part.ToUpperInvariant()))
                        throw Refuse("RUNTIME_MANIFEST_INVALID", path);
                }
                records.Add(path, new Digest(size, entry.Groups[3].Value));
                if (path.StartsWith("app/", StringComparison.Ordinal))
                    suppliedApp.Add(path);
                previous = path;
                position += entry.Length;
                if (entry.Groups[4].Length == 0)
                    break;
            }
            if (!ApplicationFiles.SetEquals(suppliedApp))
                throw Refuse("RUNTIME_MANIFEST_INVALID");
            if (!String.Equals(text.Substring(position), Py314Tail, StringComparison.Ordinal))
                throw Refuse("WORKER_RUNTIME_VERSION_MISMATCH");
            if (InventoryDigest(records, "python/") != Py314Inventory)
                throw Refuse("RUNTIME_PY314_INVENTORY_MISMATCH");
            if (InventoryDigest(records, "deps/") != WorkerDependencyInventory)
                throw Refuse("WORKER_DEPENDENCY_INVENTORY_MISMATCH");
            runtimeVersion = Py314Version;
            return records;
        }

        private static string InventoryDigest(Dictionary<string, Digest> records, string prefix)
        {
            var value = new StringBuilder();
            foreach (var pair in records.Where(x => x.Key.StartsWith(prefix, StringComparison.Ordinal))
                                        .OrderBy(x => x.Key, StringComparer.Ordinal))
                value.Append(pair.Key).Append('\0')
                     .Append(pair.Value.Size.ToString(System.Globalization.CultureInfo.InvariantCulture))
                     .Append('\0').Append(pair.Value.Sha256).Append('\n');
            return Hash(Utf8.GetBytes(value.ToString()));
        }

        private static void AddRecord(InventoryNode root, string path, Digest digest)
        {
            InventoryNode current = root;
            foreach (string name in path.Split('/'))
            {
                if (current.Content != null)
                    throw Refuse("RUNTIME_MANIFEST_INVALID", path);
                if (!current.Children.TryGetValue(name, out InventoryNode next))
                {
                    next = new InventoryNode(name);
                    current.Children.Add(name, next);
                }
                if (name != next.Name)
                    throw Refuse("RUNTIME_MANIFEST_INVALID", path);
                current = next;
            }
            if (current.Content != null || current.Children.Count != 0)
                throw Refuse("RUNTIME_MANIFEST_INVALID", path);
            current.Content = digest;
        }

        private static void VerifyTree(Lease lease, string path, InventoryNode node, HashSet<string> writers)
        {
            Hold(lease, path, true, false, writers, DirectoryMutation, true);
            string[] actual = Names(path);
            var expected = new HashSet<string>(node.Children.Keys, StringComparer.Ordinal);
            RequireInventory(path, actual, expected, expected, "RUNTIME_INVENTORY_MISMATCH");
            lease.Inventories.Add(path, actual);
            foreach (InventoryNode member in node.Children.Values)
            {
                string filePath = Path.Combine(path, member.Name);
                if (member.Content == null)
                {
                    VerifyTree(lease, filePath, member, writers);
                    continue;
                }
                HeldPath entry = Hold(lease, filePath, false, true, writers, FileMutation, true);
                if (entry.Length != member.Content.Size || Hash(entry.Stream) != member.Content.Sha256)
                    throw Refuse("RUNTIME_FILE_HASH_MISMATCH", filePath);
            }
        }

        private static void RequireInventory(string path, string[] actual, HashSet<string> needed, HashSet<string> allowed, string code)
        {
            var missing = new SortedSet<string>(needed, StringComparer.Ordinal);
            missing.ExceptWith(actual);
            var extra = new SortedSet<string>(actual, StringComparer.Ordinal);
            extra.ExceptWith(allowed);
            if (missing.Count != 0 || extra.Count != 0 || new HashSet<string>(actual, StringComparer.OrdinalIgnoreCase).Count != actual.Length)
            {
                var error = Refuse(code, path + " missing=[" + String.Join(",", missing) + "] extra=[" + String.Join(",", extra) + "]");
                error.Data["MissingFiles"] = missing.ToArray();
                error.Data["ExtraFiles"] = extra.ToArray();
                throw error;
            }
        }

        private static string[] Names(string path)
        {
            return Directory.EnumerateFileSystemEntries(path).Select(Path.GetFileName).ToArray();
        }

        private static void HoldProgramFiles(Lease lease, HashSet<string> writers)
        {
            RequireNtfs(@"C:\");
            Hold(lease, @"C:\", true, false, writers, AncestorMutation, false);
            Hold(lease, ProgramFiles, true, false, writers, DirectoryMutation, false);
        }

        private static HeldPath Hold(Lease lease, string path, bool directory, bool readData, HashSet<string> writers, uint forbidden, bool inspectInheritOnly)
        {
            // Request file read data or directory list access so the read-only sharing mode participates.
            uint access = ReadControl | ReadAttributes | (directory ? 1u : GenericRead);
            SafeFileHandle handle = OpenPath(path, access, ShareRead);
            HeldPath entry = null;
            try
            {
                Identity id = Inspect(handle, path, directory, out long length);
                if (lease.Paths.Count > 0 && lease.Paths[0].Id.Volume != id.Volume)
                    throw Refuse("BOOTSTRAP_VOLUME_CHANGED", path);
                RequireAcl(handle, path, writers, forbidden, inspectInheritOnly);
                entry = new HeldPath(path, directory, id, length, handle, readData, forbidden, inspectInheritOnly);
                lease.Paths.Add(entry);
                return entry;
            }
            catch
            {
                if (entry != null)
                    entry.Dispose();
                else
                    handle.Dispose();
                throw;
            }
        }

        private static SafeFileHandle OpenPath(string path, uint access, uint share)
        {
            SafeFileHandle handle = CreateFileW(path, access, share, IntPtr.Zero, OpenExisting, OpenFlags, IntPtr.Zero);
            if (handle.IsInvalid)
            {
                int code = Marshal.GetLastWin32Error();
                handle.Dispose();
                throw Refuse("BOOTSTRAP_OPEN_FAILED", path + " win32=" + code);
            }
            return handle;
        }

        private static Identity Inspect(SafeFileHandle handle, string path, bool directory, out long length)
        {
            if (!GetTagInfo(handle, 9, out AttributeTag tag, 8))
                throw Refuse("BOOTSTRAP_IDENTITY_UNAVAILABLE", path);
            if ((tag.Attributes & ReparseAttribute) != 0)
                throw Refuse("BOOTSTRAP_REPARSE_POINT", path);
            if (((tag.Attributes & DirectoryAttribute) != 0) != directory)
                throw Refuse("BOOTSTRAP_TYPE_MISMATCH", path);
            if (!GetStandardInfo(handle, 1, out StandardInfo standard, Marshal.SizeOf<StandardInfo>()) ||
                standard.DeletePending != 0 || (standard.Directory != 0) != directory)
                throw Refuse("BOOTSTRAP_IDENTITY_UNAVAILABLE", path);
            if (!directory && standard.LinkCount != 1)
                throw Refuse("BOOTSTRAP_HARD_LINK", path);
            if (!GetIdInfo(handle, 18, out Identity identity, Marshal.SizeOf<Identity>()) ||
                (identity.FileIdLow == 0 && identity.FileIdHigh == 0))
                throw Refuse("BOOTSTRAP_IDENTITY_UNAVAILABLE", path);
            length = standard.EndOfFile;
            return identity;
        }

        private static void RequireAcl(SafeFileHandle handle, string path, HashSet<string> writers, uint forbidden, bool inspectInheritOnly)
        {
            // Request the self-relative owner and DACL on the same handle used for identity and hashing.
            uint status = GetSecurityInfo(handle, 1, 5, out IntPtr owner, IntPtr.Zero, out IntPtr dacl,
                                          IntPtr.Zero, out IntPtr descriptor);
            if (status != 0)
                throw Refuse("BOOTSTRAP_ACL_UNREADABLE", path + " win32=" + status);
            try
            {
                if (owner == IntPtr.Zero || dacl == IntPtr.Zero || descriptor == IntPtr.Zero)
                    throw Refuse("BOOTSTRAP_ACL_UNSAFE", path);
                uint size = GetSecurityDescriptorLength(descriptor);
                if (size == 0 || size > 131072)
                    throw Refuse("BOOTSTRAP_ACL_UNSAFE", path);
                var bytes = new byte[size];
                Marshal.Copy(descriptor, bytes, 0, bytes.Length);
                var security = new RawSecurityDescriptor(bytes, 0);
                string ownerSid = security.Owner?.Value;
                if (ownerSid == null || !writers.Contains(ownerSid) || security.DiscretionaryAcl == null)
                    throw Refuse("BOOTSTRAP_ACL_UNSAFE", path);
                foreach (GenericAce generic in security.DiscretionaryAcl)
                {
                    if (!inspectInheritOnly && (generic.AceFlags & AceFlags.InheritOnly) != 0)
                        continue;
                    if (!(generic is CommonAce ace) || ace.IsCallback ||
                        (ace.AceQualifier != AceQualifier.AccessAllowed && ace.AceQualifier != AceQualifier.AccessDenied))
                        throw Refuse("BOOTSTRAP_ACL_UNSAFE", path);
                    if (ace.AceQualifier == AceQualifier.AccessDenied)
                        continue;
                    uint mask = unchecked((uint)ace.AccessMask);
                    if ((mask & 0x40000000) != 0)
                        mask |= 0x120116;
                    if ((mask & 0x10000000) != 0)
                        mask |= 0x1F01FF;
                    string trustee = ace.SecurityIdentifier.Value;
                    if (trustee == OwnerRightsSid)
                        trustee = ownerSid;
                    if ((mask & forbidden) != 0 && !writers.Contains(trustee))
                        throw Refuse("BOOTSTRAP_ACL_UNSAFE", path);
                }
            }
            finally
            {
                if (descriptor != IntPtr.Zero)
                    LocalFree(descriptor);
            }
        }

        private static string FullLocalPath(string path)
        {
            if (String.IsNullOrEmpty(path) || path.Length < 3 || path[1] != ':' || path[2] != '\\' ||
                path.IndexOf(':', 2) >= 0 || path.IndexOf('/') >= 0)
                throw Refuse("BOOTSTRAP_LOCAL_PATH_REQUIRED");
            string full = Path.GetFullPath(path);
            if (!String.Equals(full, path, StringComparison.OrdinalIgnoreCase))
                throw Refuse("BOOTSTRAP_LOCAL_PATH_REQUIRED");
            return full;
        }

        private static void RequireNtfs(string drive)
        {
            var fileSystem = new StringBuilder(32);
            if (GetDriveTypeW(drive) != 3 ||
                !GetVolumeInformationW(drive, IntPtr.Zero, 0, IntPtr.Zero, IntPtr.Zero,
                                       out uint flags, fileSystem, fileSystem.Capacity) ||
                fileSystem.ToString() != "NTFS" || (flags & 8) == 0)
                throw Refuse("BOOTSTRAP_NTFS_REQUIRED");
        }

        private static byte[] ReadSmall(HeldPath item, int max)
        {
            if (item.Length < 0 || item.Length > max)
                throw Refuse("BOOTSTRAP_CONTROL_SIZE_INVALID", item.Path);
            byte[] bytes = new byte[item.Length];
            int position = 0;
            while (position < bytes.Length)
            {
                int n = item.Stream.Read(bytes, position, bytes.Length - position);
                if (n <= 0)
                    throw Refuse("BOOTSTRAP_CONTROL_READ_FAILED", item.Path);
                position += n;
            }
            if (item.Stream.ReadByte() != -1)
                throw Refuse("BOOTSTRAP_CONTROL_READ_FAILED", item.Path);
            return bytes;
        }

        private static string Decode(byte[] bytes, string error)
        {
            try { return Utf8.GetString(bytes); }
            catch (DecoderFallbackException) { throw Refuse(error); }
        }

        private static string Hash(byte[] bytes)
        {
            using (SHA256 sha = SHA256.Create())
                return Convert.ToHexString(sha.ComputeHash(bytes)).ToLowerInvariant();
        }

        private static string Hash(Stream stream)
        {
            using (SHA256 sha = SHA256.Create())
                return Convert.ToHexString(sha.ComputeHash(stream)).ToLowerInvariant();
        }

        private static Regex Pattern(string pattern)
        {
            return new Regex(pattern, RegexOptions.CultureInvariant, TimeSpan.FromSeconds(5));
        }

        private static InvalidDataException Refuse(string code, string detail = null)
        {
            return new InvalidDataException(detail == null ? code : code + ": " + detail);
        }

        public sealed class Lease : IDisposable
        {
            private bool disposed;
            private readonly HashSet<string> writers;
            internal string RootPath { get; }
            internal List<HeldPath> Paths { get; } = new List<HeldPath>();
            internal Dictionary<string, string[]> Inventories { get; } = new Dictionary<string, string[]>(StringComparer.Ordinal);
            public string CandidateHead { get; internal set; }
            public string ManifestSha256 { get; internal set; }
            public string LauncherSha256 { get; internal set; }
            public string VerifierSha256 { get; internal set; }
            public string HelperSha256 { get; internal set; }
            public int FileCount { get; internal set; }
            public string RuntimeVersion { get; internal set; }
            public string AclStatus { get { return "VERIFIED"; } }
            public string[] MissingFiles { get { return Array.Empty<string>(); } }
            public string[] ExtraFiles { get { return Array.Empty<string>(); } }

            internal Lease(string root, HashSet<string> writers)
            {
                RootPath = root;
                this.writers = writers;
            }

            public void Revalidate()
            {
                if (disposed)
                    throw new ObjectDisposedException(nameof(Lease));
                foreach (HeldPath item in Paths)
                {
                    Identity current = Inspect(item.Handle, item.Path, item.Directory, out long heldLength);
                    RequireAcl(item.Handle, item.Path, writers, item.ForbiddenRights, item.InspectInheritOnly);
                    using (SafeFileHandle named = OpenPath(item.Path, ReadAttributes, ShareAll))
                    {
                        Identity byName = Inspect(named, item.Path, item.Directory, out long namedLength);
                        if (!current.Equals(item.Id) || !byName.Equals(item.Id) ||
                            (!item.Directory && (heldLength != item.Length || namedLength != item.Length)))
                            throw Refuse("BOOTSTRAP_PATH_IDENTITY_CHANGED", item.Path);
                    }
                }
                foreach (var inventory in Inventories)
                {
                    var expected = new HashSet<string>(inventory.Value, StringComparer.Ordinal);
                    RequireInventory(inventory.Key, Names(inventory.Key), expected, expected, "BOOTSTRAP_INVENTORY_CHANGED");
                }
            }

            public int RunWorker()
            {
                if (!String.Equals(RootPath, Root, StringComparison.OrdinalIgnoreCase))
                    throw Refuse("BOOTSTRAP_FIXED_ROOT_REQUIRED");
                return RunVerifiedWorker();
            }

            private int RunVerifiedWorker()
            {
                Revalidate();
                // Inspect only the mode flags. Secret values are never read or copied.
                foreach (string key in new[] {"MERCHANT_MODEL_MODE", "MERCHANT_MODEL_LIVE_ENABLED",
                    "MERCHANT_MODEL_KEY", "MERCHANT_MODEL_APPROVAL", "MERCHANT_MODEL_APPROVAL_MAC",
                    "MERCHANT_MODEL_APPROVAL_SECRET"})
                    if (GetEnvironmentVariableW(key, IntPtr.Zero, 0) != 0)
                        throw Refuse("WORKER_UNAUTHORIZED_MODEL_MODE");
                using (WorkerChild worker = LaunchChild(Path.Combine(RootPath,"runtime","python"), WorkerProgram))
                {
                    Revalidate();
                    return worker.Wait();
                }
            }

            public void Dispose()
            {
                if (disposed)
                    return;
                disposed = true;
                for (int index = Paths.Count - 1; index >= 0; index--)
                    Paths[index].Dispose();
                Paths.Clear();
            }
        }

        private const string WorkerProgram =
            "import sys\n" +
            "if sys.version_info[:3] != (3,14,10) or sys.maxsize != (1<<63)-1 or not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode): sys.exit('WORKER_INTERPRETER_MISMATCH')\n" +
            "from pathlib import Path\n" +
            "from ctypes import WinDLL\n" +
            "p=Path(sys.executable).parent\n" +
            "if list(map(Path,sys.path)) != [p/'python314.zip',p,p.parent/'deps']: sys.exit('WORKER_PATH_MISMATCH')\n" +
            "if not WinDLL('kernel32.dll').SetDefaultDllDirectories(0xe00): sys.exit('WORKER_DLL_POLICY_FAILED')\n" +
            "def only_loopback(event,args):\n" +
            "    if event in ('socket.connect','socket.bind') and (not isinstance(args[1],tuple) or args[1][0] not in ('127.0.0.1','::1')): raise RuntimeError('WORKER_NON_LOOPBACK_REFUSED')\n" +
            "    if event == 'socket.getaddrinfo' and args[0] not in ('127.0.0.1','::1'): raise RuntimeError('WORKER_DNS_REFUSED')\n" +
            "    if event in ('socket.gethostbyname','socket.gethostbyname_ex','socket.gethostbyaddr','socket.sendto','socket.sendmsg'): raise RuntimeError('WORKER_NETWORK_REFUSED')\n" +
            "sys.addaudithook(only_loopback)\n" +
            "from runpy import run_path\n" +
            "entry=p.parent/'app'/'merchant_slice'/'worker.py'\n" +
            "sys.path.insert(0,str(entry.parent))\n" +
            "run_path(str(entry),run_name='__main__')";

        private static WorkerChild LaunchChild(string working, string program)
        {
            string exe = Path.Combine(working, "python.exe");
            var command = new StringBuilder("\"" + exe + "\" -I -B -S -u -c \"" + program + "\"");
            var systemDirectory = new StringBuilder(260);
            uint got = GetSystemDirectoryW(systemDirectory, (uint)systemDirectory.Capacity);
            if (got == 0 || got >= systemDirectory.Capacity)
                throw Refuse("BOOTSTRAP_SYSTEM_PATH_UNAVAILABLE");
            string system = systemDirectory.ToString();
            string windows = Path.GetDirectoryName(system);
            string environment = "PATH=" + system + ";" + windows + "\0SystemRoot=" + windows + "\0WINDIR=" + windows + "\0\0";
            var limits = new JobLimits { Basic = new JobBasicLimits { Flags = 0x2008, ActiveProcessLimit = 1 } };
            IntPtr job = CreateJobObjectW(IntPtr.Zero, null);
            if (job == IntPtr.Zero)
                throw Refuse("WORKER_JOB_CREATE_FAILED");
            bool transferred = false, initialized = false;
            IntPtr block = IntPtr.Zero, attributes = IntPtr.Zero, handles = IntPtr.Zero;
            var std = new IntPtr[3];
            ProcessInfo process = default;
            try
            {
                if (!SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf<JobLimits>()))
                    throw Refuse("WORKER_JOB_POLICY_FAILED");
                IntPtr self = GetCurrentProcess();
                for (int i = 0; i < 3; ++i)
                    if (!DuplicateHandle(self, GetStdHandle(-10 - i), self, out std[i], 0, true, 2))
                        throw Refuse("WORKER_STANDARD_PIPE_UNAVAILABLE");
                IntPtr size = IntPtr.Zero;
                InitializeProcThreadAttributeList(IntPtr.Zero, 1, 0, ref size);
                if (size == IntPtr.Zero)
                    throw Refuse("WORKER_PIPE_ALLOWLIST_FAILED");
                attributes = Marshal.AllocHGlobal(size);
                initialized = InitializeProcThreadAttributeList(attributes, 1, 0, ref size);
                if (!initialized)
                    throw Refuse("WORKER_PIPE_ALLOWLIST_FAILED");
                handles = Marshal.AllocHGlobal(IntPtr.Size * 3);
                Marshal.Copy(std, 0, handles, 3);
                if (!UpdateProcThreadAttribute(attributes, 0, new IntPtr(0x20002), handles,
                                               new IntPtr(IntPtr.Size * 3), IntPtr.Zero, IntPtr.Zero))
                    throw Refuse("WORKER_PIPE_ALLOWLIST_FAILED");
                var startup = new StartupInfoEx {
                    Info = new StartupInfo {
                        Size = Marshal.SizeOf<StartupInfoEx>(), Flags = 0x100,
                        StandardInput = std[0], StandardOutput = std[1], StandardError = std[2]
                    },
                    Attributes = attributes
                };
                block = Marshal.StringToHGlobalUni(environment);
                // EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED.
                if (!CreateWorkerProcess(exe, command, IntPtr.Zero, IntPtr.Zero, true, 0x80404, block,
                                         working, ref startup, out process))
                    throw Refuse("WORKER_PROCESS_START_FAILED");
                if (!AssignProcessToJobObject(job, process.Process) || ResumeThread(process.Thread) == UInt32.MaxValue)
                    throw Refuse("WORKER_JOB_ASSIGN_FAILED");
                var child = new WorkerChild(job, process.Process, process.ProcessId);
                transferred = true;
                return child;
            }
            finally
            {
                if (block != IntPtr.Zero)
                    Marshal.FreeHGlobal(block);
                if (initialized)
                    DeleteProcThreadAttributeList(attributes);
                if (attributes != IntPtr.Zero)
                    Marshal.FreeHGlobal(attributes);
                if (handles != IntPtr.Zero)
                    Marshal.FreeHGlobal(handles);
                foreach (IntPtr handle in std)
                    if (handle != IntPtr.Zero)
                        CloseHandle(handle);
                if (process.Thread != IntPtr.Zero)
                    CloseHandle(process.Thread);
                if (!transferred)
                {
                    if (process.Process != IntPtr.Zero)
                    {
                        TerminateProcess(process.Process, 2);
                        CloseHandle(process.Process);
                    }
                    CloseHandle(job);
                }
            }
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct StartupInfoEx { internal StartupInfo Info; internal IntPtr Attributes; }
        [DllImport("kernel32.dll", EntryPoint="CreateProcessW", CharSet=CharSet.Unicode, SetLastError=true)]
        private static extern bool CreateWorkerProcess(string path, StringBuilder command, IntPtr pa, IntPtr ta,
            bool inherit, uint flags, IntPtr env, string cwd, ref StartupInfoEx startup, out ProcessInfo process);
        [DllImport("kernel32.dll", ExactSpelling=true)]
        private static extern IntPtr GetCurrentProcess();
        [DllImport("kernel32.dll", ExactSpelling=true)]
        private static extern IntPtr GetStdHandle(int kind);
        [DllImport("kernel32.dll", ExactSpelling=true, SetLastError=true)]
        private static extern bool DuplicateHandle(IntPtr source, IntPtr handle, IntPtr target,
            out IntPtr duplicate, uint access, bool inherit, uint options);
        [DllImport("kernel32.dll", ExactSpelling=true, SetLastError=true)]
        private static extern bool InitializeProcThreadAttributeList(IntPtr list, int count, uint flags, ref IntPtr size);
        [DllImport("kernel32.dll", ExactSpelling=true, SetLastError=true)]
        private static extern bool UpdateProcThreadAttribute(IntPtr list, uint flags, IntPtr attr, IntPtr value,
            IntPtr size, IntPtr previous, IntPtr returned);
        [DllImport("kernel32.dll", ExactSpelling=true)]
        private static extern void DeleteProcThreadAttributeList(IntPtr list);

        [DllImport("kernel32.dll", ExactSpelling=true, CharSet=CharSet.Unicode, SetLastError=true)]
        private static extern uint GetEnvironmentVariableW(string name, IntPtr value, uint capacity);

        private sealed class WorkerChild : IDisposable
        {
            private IntPtr job, process;
            public uint ProcessId { get; }
            internal WorkerChild(IntPtr job, IntPtr process, uint pid)
            {
                this.job = job;
                this.process = process;
                ProcessId = pid;
            }
            internal int Wait()
            {
                uint wait = WaitForSingleObject(process, 12000);
                if (wait == 258) return 124;
                if (wait != 0 || !GetExitCodeProcess(process, out uint code))
                    throw Refuse("BROKER_PROCESS_STATUS_UNAVAILABLE");
                return unchecked((int)code);
            }
            public void Dispose()
            {
                if (job == IntPtr.Zero)
                    return;
                CloseHandle(job);
                job = IntPtr.Zero;
                WaitForSingleObject(process, 5000);
                CloseHandle(process);
                process = IntPtr.Zero;
            }
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct JobBasicLimits
        {
            internal long PerProcessUserTime, PerJobUserTime;
            internal uint Flags;
            internal UIntPtr MinWorkingSet, MaxWorkingSet;
            internal uint ActiveProcessLimit;
            internal UIntPtr Affinity;
            internal uint PriorityClass, SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct JobLimits
        {
            internal JobBasicLimits Basic;
            internal ulong ReadOperations, WriteOperations, OtherOperations, ReadBytes, WriteBytes, OtherBytes;
            internal UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
        }

        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, ExactSpelling=true, SetLastError=true)]
        private static extern IntPtr CreateJobObjectW(IntPtr attributes, string name);

        [DllImport("kernel32.dll", ExactSpelling=true, SetLastError=true)]
        private static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref JobLimits limits, uint size);

        [DllImport("kernel32.dll", ExactSpelling=true, SetLastError=true)]
        private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

        [DllImport("kernel32.dll", ExactSpelling=true, SetLastError=true)]
        private static extern uint ResumeThread(IntPtr thread);

        [DllImport("kernel32.dll", ExactSpelling=true, SetLastError=true)]
        private static extern bool TerminateProcess(IntPtr process, uint code);

        internal sealed class HeldPath : IDisposable
        {
            public string Path { get; }
            public bool Directory { get; }
            public Identity Id { get; }
            public long Length { get; }
            public SafeFileHandle Handle { get; }
            public FileStream Stream { get; }
            public uint ForbiddenRights { get; }
            public bool InspectInheritOnly { get; }

            public HeldPath(string path, bool directory, Identity id, long length, SafeFileHandle handle, bool readData,
                            uint forbiddenRights, bool inspectInheritOnly)
            {
                Path = path;
                Directory = directory;
                Id = id;
                Length = length;
                Handle = handle;
                ForbiddenRights = forbiddenRights;
                InspectInheritOnly = inspectInheritOnly;
                if (readData)
                    Stream = new FileStream(handle, FileAccess.Read, 1, false);
            }

            public void Dispose()
            {
                if (Stream != null)
                    Stream.Dispose();
                else
                    Handle.Dispose();
            }
        }

        private sealed class InventoryNode
        {
            public string Name { get; }
            public Dictionary<string, InventoryNode> Children { get; } = new Dictionary<string, InventoryNode>(StringComparer.OrdinalIgnoreCase);
            public Digest Content { get; set; }

            public InventoryNode(string name)
            {
                Name = name;
            }
        }

        private sealed class Digest
        {
            public int Size { get; }
            public string Sha256 { get; }

            public Digest(int size, string sha256)
            {
                Size = size;
                Sha256 = sha256;
            }
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct AttributeTag { public uint Attributes, Tag; }

        [StructLayout(LayoutKind.Sequential)]
        private struct StandardInfo
        {
            public long AllocationSize, EndOfFile;
            public uint LinkCount;
            public byte DeletePending, Directory;
        }

        [StructLayout(LayoutKind.Sequential)]
        internal struct Identity : IEquatable<Identity>
        {
            public ulong Volume, FileIdLow, FileIdHigh;

            public bool Equals(Identity other)
            {
                return Volume == other.Volume && FileIdLow == other.FileIdLow && FileIdHigh == other.FileIdHigh;
            }
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct StartupInfo
        {
            public int Size;
            public IntPtr Reserved, Desktop, Title;
            public uint X, Y, XSize, YSize, XCountChars, YCountChars, FillAttribute, Flags;
            public ushort ShowWindow, ReservedLength;
            public IntPtr ReservedBytes, StandardInput, StandardOutput, StandardError;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct ProcessInfo
        {
            public IntPtr Process, Thread;
            public uint ProcessId, ThreadId;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        private static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr security,
            uint creation, uint options, IntPtr template);

        [DllImport("kernel32.dll", EntryPoint = "GetFileInformationByHandleEx", SetLastError = true)]
        private static extern bool GetTagInfo(SafeFileHandle handle, int infoClass, out AttributeTag info, int size);

        [DllImport("kernel32.dll", EntryPoint = "GetFileInformationByHandleEx", SetLastError = true)]
        private static extern bool GetStandardInfo(SafeFileHandle handle, int infoClass, out StandardInfo info, int size);

        [DllImport("kernel32.dll", EntryPoint = "GetFileInformationByHandleEx", SetLastError = true)]
        private static extern bool GetIdInfo(SafeFileHandle handle, int infoClass, out Identity info, int size);

        [DllImport("advapi32.dll", ExactSpelling = true)]
        private static extern uint GetSecurityInfo(SafeFileHandle handle, int objectType, uint securityInformation,
            out IntPtr owner, IntPtr group, out IntPtr dacl, IntPtr sacl, out IntPtr descriptor);

        [DllImport("advapi32.dll", ExactSpelling = true)]
        private static extern uint GetSecurityDescriptorLength(IntPtr descriptor);

        [DllImport("kernel32.dll", ExactSpelling = true)]
        private static extern IntPtr LocalFree(IntPtr memory);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern uint GetDriveTypeW(string root);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        private static extern bool GetVolumeInformationW(string root, IntPtr volumeName, int volumeNameLength,
            IntPtr serial, IntPtr maxComponent, out uint flags, StringBuilder fileSystem, int fileSystemLength);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        private static extern uint GetSystemDirectoryW(StringBuilder buffer, uint size);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        private static extern bool CreateProcessW(string path, StringBuilder command, IntPtr processAttributes,
            IntPtr threadAttributes, bool inherit, uint flags, IntPtr environment, string workingDirectory,
            ref StartupInfo startup, out ProcessInfo process);

        [DllImport("kernel32.dll", SetLastError = true, ExactSpelling = true)]
        private static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);

        [DllImport("kernel32.dll", SetLastError = true, ExactSpelling = true)]
        private static extern bool GetExitCodeProcess(IntPtr handle, out uint exitCode);

        [DllImport("kernel32.dll", ExactSpelling = true)]
        private static extern bool CloseHandle(IntPtr handle);
    }
}
