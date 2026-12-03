using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32.SafeHandles;

namespace Llmall.Canary
{
    public sealed class RuntimeBootstrap
    {
        private const string Root = @"C:\Program Files\llmall-canary";
        private const string ProgramFiles = @"C:\Program Files";
        private const string Baseline = "0efc67434dbeaff599f94424ba05440dd11840db";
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
            "Launch-Canary.ps1", "Verify-Runtime-Before-Launch.ps1", "CanaryBootstrap.cs",
            "runtime-identity-pin.json", "runtime-source-manifest.json", "provider-policy.json"
        };
        private static readonly string[] OptionalRootFiles = {
            "approval-authority-pins.json", "run-enrollment.json",
            "Initialize-CanaryUser.ps1", "Approve-CanaryRun.ps1", "canary_user_tool.py"
        };
        private static readonly HashSet<string> ApplicationFiles = new HashSet<string>(StringComparer.Ordinal) {
            "app/decisions/LIVE-REQUEST-HASHES.json",
            "app/evidence/canary/REQUEST-01-PLAN.json",
            "app/evidence/canary/REQUEST-02-FINDINGS.json",
            "app/evidence/canary/SYNTHETIC-STORES.json",
            "app/evidence/canary/replay_boundary.py",
            "app/evidence/canary/run_live_canary.py",
            "app/evidence/canary/runtime_identity.py",
            "app/evidence/canary/user_key_store.py",
            "app/evidence/canary/windows_boundary.py",
            "app/llmall-ai-agent/merchant_slice/__init__.py",
            "app/llmall-ai-agent/merchant_slice/model_provider.py",
            "app/llmall-ai-agent/merchant_slice/question_scope.py",
            "app/llmall-ai-agent/merchant_slice/reasoning.py",
            "app/llmall-ai-agent/merchant_slice/requirements.txt",
            "app/llmall-ai-agent/merchant_slice/worker.py"
        };
        private static readonly string[] RequiredPythonFiles = {
            "python/python.exe", "python/python312.dll", "python/python3.dll", "python/vcruntime140.dll",
            "python/vcruntime140_1.dll", "python/python312._pth",
            "python/Lib/os.py", "python/Lib/encodings/__init__.py",
            "python/DLLs/_ctypes.pyd", "python/DLLs/_hashlib.pyd",
            "python/deps/httpx/__init__.py", "python/deps/langgraph/graph/__init__.py",
            "python/deps/langsmith/__init__.py", "python/deps/pydantic/__init__.py"
        };

        private const string Py314Version = "3.14.10";
        private const string Py314Source = "CPYTHON_ORG_3.14.10_WIN_AMD64_EMBEDDED";
        private const string Py314Archive = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159";
        private const string Py314Inventory = "b48ea1d734967a29d50a32a9fe65410466faac0617721a7687f225203b2923d4";
        private const string Py314Tail = "},\"runtimeArchiveSha256\":\"" + Py314Archive +
            "\",\"runtimeSource\":\"" + Py314Source + "\",\"version\":2}";
        private static readonly string[] Py314RequiredDeps = {
            "deps/httpx/__init__.py", "deps/langgraph/graph/__init__.py",
            "deps/langsmith/__init__.py", "deps/pydantic/__init__.py"
        };

        private static readonly Regex HeadPattern = Pattern(@"\A[0-9a-f]{40}\z");
        private static readonly Regex DigestPattern = Pattern(@"\A[0-9a-f]{64}\z");
        private static readonly Regex PinPattern = Pattern("\\A\\{\"candidateHead\":\"([0-9a-f]{40})\",\"manifestSha256\":\"([0-9a-f]{64})\"\\}\\z");
        private static readonly Regex ManifestPrefix = Pattern("\\A\\{\"baselineHead\":\"" + Baseline + "\",\"candidateHead\":\"([0-9a-f]{40})\",\"files\":\\{");
        private static readonly Regex ManifestRecord = Pattern("\\G\"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)\":\\{\"bytes\":(0|[1-9][0-9]{0,8}),\"sha256\":\"([0-9a-f]{64})\"\\}(,?)");
        private static readonly Regex StagePattern = Pattern(@"\Allmall-canary\.stage\.[a-f0-9]{32}\z");
        private static readonly Regex DevicePattern = Pattern(@"\A(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|\z)");

        public static Lease Open(string root, string expectedHead, string expectedHash)
        {
            root = FullLocalPath(root);
            bool fixedRoot = String.Equals(root, Root, StringComparison.OrdinalIgnoreCase);
            bool stage = String.Equals(Path.GetDirectoryName(root), ProgramFiles, StringComparison.OrdinalIgnoreCase)
                && StagePattern.IsMatch(Path.GetFileName(root));
            if (!fixedRoot && !stage)
                throw Refuse("BOOTSTRAP_FIXED_ROOT_REQUIRED");
            bool supplied = !String.IsNullOrEmpty(expectedHead) || !String.IsNullOrEmpty(expectedHash);
            if ((stage || supplied) && (!HeadPattern.IsMatch(expectedHead ?? "") || !DigestPattern.IsMatch(expectedHash ?? "")))
                throw Refuse("REVIEW_IDENTITY_INVALID");
            return Verify(root, expectedHead, expectedHash, TrustWriters, false);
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
                    bool readData = name == "Launch-Canary.ps1" || name == "Verify-Runtime-Before-Launch.ps1" ||
                        name == "CanaryBootstrap.cs" || name == "runtime-identity-pin.json" || name == "runtime-source-manifest.json";
                    controls.Add(name, Hold(lease, Path.Combine(lease.RootPath, name), false, readData, writers, FileMutation, true));
                }
                Match pin = PinPattern.Match(Decode(ReadSmall(controls["runtime-identity-pin.json"], 2048), "RUNTIME_PIN_INVALID"));
                if (!pin.Success || pin.Groups[1].Value == Baseline)
                    throw Refuse("RUNTIME_PIN_INVALID");
                lease.CandidateHead = pin.Groups[1].Value;
                lease.ManifestSha256 = pin.Groups[2].Value;
                if ((!String.IsNullOrEmpty(expectedHead) || !String.IsNullOrEmpty(expectedHash)) &&
                    (lease.CandidateHead != expectedHead || lease.ManifestSha256 != expectedHash))
                    throw Refuse("REVIEW_IDENTITY_MISMATCH");

                byte[] manifest = ReadSmall(controls["runtime-source-manifest.json"], 2000000);
                if (Hash(manifest) != lease.ManifestSha256)
                    throw Refuse("RUNTIME_MANIFEST_HASH_MISMATCH");
                var files = ParseManifest(manifest, lease.CandidateHead, out string runtimeVersion);
                lease.RuntimeVersion = runtimeVersion;
                var tree = new InventoryNode("");
                foreach (var file in files)
                    AddRecord(tree, file.Key, file.Value);
                lease.FileCount = files.Count;
                lease.LauncherSha256 = Hash(ReadSmall(controls["Launch-Canary.ps1"], 262144));
                lease.VerifierSha256 = Hash(ReadSmall(controls["Verify-Runtime-Before-Launch.ps1"], 262144));
                lease.HelperSha256 = Hash(ReadSmall(controls["CanaryBootstrap.cs"], 262144));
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
            string tail = text.Substring(position);
            if (String.Equals(tail, Py314Tail, StringComparison.Ordinal))
            {
                var inventory = new StringBuilder();
                foreach (var pair in records.Where(x => x.Key.StartsWith("python/", StringComparison.Ordinal)))
                    inventory.Append(pair.Key).Append('\0')
                        .Append(pair.Value.Size.ToString(System.Globalization.CultureInfo.InvariantCulture))
                        .Append('\0').Append(pair.Value.Sha256).Append('\n');
                if (Hash(Utf8.GetBytes(inventory.ToString())) != Py314Inventory)
                    throw Refuse("RUNTIME_PY314_INVENTORY_MISMATCH");
                RequireManifestFiles(records, Py314RequiredDeps);
                runtimeVersion = Py314Version;
                return records;
            }
            if (!String.Equals(tail, "},\"version\":1}", StringComparison.Ordinal) ||
                records.Keys.Any(path => path.StartsWith("deps/", StringComparison.Ordinal) ||
                    path.StartsWith("python/python314.", StringComparison.OrdinalIgnoreCase)))
                throw Refuse("RUNTIME_MANIFEST_INVALID");
            RequireManifestFiles(records, RequiredPythonFiles);
            byte[] importPath = Utf8.GetBytes("Lib\nDLLs\ndeps\n");
            Digest importRecord = records["python/python312._pth"];
            if (importRecord.Size != importPath.Length || importRecord.Sha256 != Hash(importPath))
                throw Refuse("RUNTIME_IMPORT_CONFIG_INVALID");
            runtimeVersion = "3.12.16";
            return records;
        }

        private static void RequireManifestFiles(Dictionary<string, Digest> records, IEnumerable<string> paths)
        {
            foreach (string path in paths)
                if (!records.ContainsKey(path))
                    throw Refuse("RUNTIME_MANIFEST_INVALID", path);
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

            public int RunOfflineCanary()
            {
                if (!String.Equals(RootPath, Root, StringComparison.OrdinalIgnoreCase))
                    throw Refuse("BOOTSTRAP_FIXED_ROOT_REQUIRED");
                Revalidate();
                return RunOfflinePython(RuntimeVersion);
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

        private static int RunOfflinePython(string runtimeVersion)
        {
            string working = Path.Combine(Root, "runtime", "python");
            string python = Path.Combine(working, "python.exe");
            // Restore the exact isolated sys.path before entering the existing Runner identity guard.
            string program = "import sys\nif '.'.join(map(str,sys.version_info[:3]))!=" +
                "'" + runtimeVersion + "': sys.exit('BOOTSTRAP_INTERPRETER_VERSION_MISMATCH')\n" +
                "from pathlib import Path\np=Path(sys.executable).parent.parent/'app'/'evidence'/'canary'\n" +
                "sys.path.insert(0,str(p))\nimport run_live_canary as runner\nimport runtime_identity\ndel sys.path[0]\n" +
                "with runtime_identity.verified_runtime(p/'run_live_canary.py'):\n    code=runner.main([])\nsys.exit(code)";
            var command = new StringBuilder("\"" + python + "\" -I -B -S -c \"" + program + "\"");
            var systemDirectory = new StringBuilder(260);
            uint got = GetSystemDirectoryW(systemDirectory, (uint)systemDirectory.Capacity);
            if (got == 0 || got >= systemDirectory.Capacity)
                throw Refuse("BOOTSTRAP_SYSTEM_PATH_UNAVAILABLE");
            string system = systemDirectory.ToString();
            string windows = Path.GetDirectoryName(system);
            string environment = "PATH=" + system + ";" + windows + "\0SystemRoot=" + windows + "\0WINDIR=" + windows + "\0\0";
            IntPtr block = Marshal.StringToHGlobalUni(environment);
            var startup = new StartupInfo { Size = Marshal.SizeOf<StartupInfo>() };
            try
            {
                // The explicit environment block avoids enumerating caller environment values.
                if (!CreateProcessW(python, command, IntPtr.Zero, IntPtr.Zero, false, 0x400, block, working,
                                    ref startup, out ProcessInfo process))
                    throw Refuse("BOOTSTRAP_PROCESS_START_FAILED", "win32=" + Marshal.GetLastWin32Error());
                try
                {
                    if (WaitForSingleObject(process.Process, 0xFFFFFFFF) != 0 ||
                        !GetExitCodeProcess(process.Process, out uint status))
                        throw Refuse("BOOTSTRAP_PROCESS_STATUS_UNAVAILABLE");
                    return unchecked((int)status);
                }
                finally
                {
                    CloseHandle(process.Thread);
                    CloseHandle(process.Process);
                }
            }
            finally
            {
                Marshal.FreeHGlobal(block);
            }
        }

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
