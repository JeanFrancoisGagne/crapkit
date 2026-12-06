"""The file types crapkit measures, one tuple of suffixes per language.

Imports nothing. `crapkit claude-hook` screens every edit against this map
before it imports anything else of crapkit's, so an edit to a file crapkit
never measures costs a stat and no config parse.
"""

LANGUAGE_EXTENSIONS = {
    "typescript": (".ts", ".mts", ".cts"),
    "tsx": (".tsx",),
    "javascript": (".js", ".jsx", ".mjs", ".cjs"),
    "python": (".py",),
    "swift": (".swift",),
    "go": (".go",),
    "rust": (".rs",),
    "shell": (".sh", ".bash"),
    # lizard's six CLikeReader suffixes plus the three C++ header spellings
    # mapped explicitly to CLikeReader in analyze._SUFFIX_READERS.
    "cpp": (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh", ".hxx", ".ipp"),
    "objectivec": (".m", ".mm"),
    "vue": (".vue",),
    "java": (".java",),
    "zig": (".zig",),
    "powershell": (".ps1", ".psm1"),
    "csharp": (".cs",),
    "php": (".php",),
    "kotlin": (".kt", ".kts"),
    "ruby": (".rb",),
    "lua": (".lua",),
    "scala": (".scala",),
}
