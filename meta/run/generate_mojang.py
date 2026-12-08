import copy
import hashlib
import re
import os
from collections import defaultdict, namedtuple
from operator import attrgetter
from pprint import pprint
from packaging import version as pversion
from typing import Optional, List

from meta.common import ensure_component_dir, launcher_path, upstream_path
from meta.common.mojang import (
    STATIC_LEGACY_SERVICES_FILE,
    VERSION_MANIFEST_FILE,
    MINECRAFT_COMPONENT,
    LWJGL3_COMPONENT,
    LWJGL_COMPONENT,
    STATIC_OVERRIDES_FILE,
    VERSIONS_DIR,
    LIBRARY_PATCHES_FILE,
)
from meta.model import (
    MetaVersion,
    Library,
    GradleSpecifier,
    MojangLibraryDownloads,
    MojangArtifact,
    Dependency,
    MetaPackage,
    MojangRule,
    MojangRules,
    OSRule,
)
from meta.model.mojang import (
    LegacyServices,
    MojangIndexWrap,
    MojangIndex,
    MojangVersion,
    LegacyOverrideIndex,
    LibraryPatches,
    SUPPORTED_FEATURES,
)

APPLY_SPLIT_NATIVES_WORKAROUND = True

LAUNCHER_DIR = launcher_path()
UPSTREAM_DIR = upstream_path()

ensure_component_dir(MINECRAFT_COMPONENT)
ensure_component_dir(LWJGL_COMPONENT)
ensure_component_dir(LWJGL3_COMPONENT)


def map_log4j_artifact(name):
    version = name.version
    if version == "2.0-beta9":
        return "2.0-beta9-fixed", "https://files.prismlauncher.org/maven/%s"

    x = pversion.parse(version)
    if x <= pversion.parse("2.0"):
        if name.artifact == "log4j-core":
            return "2.0-rc2-fixed", "https://files.prismlauncher.org/maven/%s"
        else:
            # NOTE: only log4j-core needs to be patched according to https://access.redhat.com/security/vulnerabilities/RHSB-2021-009
            return None, None
    if x <= pversion.parse("2.17.1"):
        return (
            "2.17.1",
            "https://repo1.maven.org/maven2/%s",
        )  # This is the only version that's patched (as of 2022/02/19)
    return None, None


LOG4J_HASHES = {
    "2.0-beta9-fixed": {
        "log4j-api": {
            "sha1": "b61eaf2e64d8b0277e188262a8b771bbfa1502b3",
            "size": 107347,
        },
        "log4j-core": {
            "sha1": "677991ea2d7426f76309a73739cecf609679492c",
            "size": 677588,
        },
    },
    "2.0-rc2-fixed": {
        "log4j-core": {
            "sha1": "8eeb0cfcb0394cff9ba39f166541ff9af01289e1",
            "size": 767788
        }
    },
    "2.17.1": {
        "log4j-api": {
            "sha1": "d771af8e336e372fb5399c99edabe0919aeaf5b2",
            "size": 301872,
        },
        "log4j-core": {
            "sha1": "779f60f3844dadc3ef597976fcb1e5127b1f343d",
            "size": 1790452,
        },
        "log4j-slf4j18-impl": {
            "sha1": "ca499d751f4ddd8afb016ef698c30be0da1d09f7",
            "size": 21268,
        },
    },
}

# We want versions that contain natives for all platforms. If there are multiple, pick the latest one
# LWJGL versions we want
PASS_VARIANTS = [
    "eb3e53fe21cbcccda364424ff74242f85c024cc8",  # 3.4.3-mojang (2026-12-01 13:01:32+00:00)
    "afbe4bd9a1700fae0834fdfc834b4c0f19188aa2",  # 3.4.3 (2026-09-01 11:29:01+00:00)
    "fd17e8d3473d57ff4141a36cbfcfabade5fbb7c5",  # 3.4.2 (2026-07-21 11:45:42+00:00)
    "c676f0ddd64cbf889c144793a4b7cdf39b08dc60",  # 3.4.1 (2026-07-16 13:59:30+00:00) SDL
    "2b00f31688148fc95dbc8c8ef37308942cf0dce0",  # 3.3.6 (2025-10-21 11:38:51+00:00)
    "73974b3af2afeb5b272ffbadcd7963014387c84f",  # 3.3.3 (2024-05-22 16:25:41+00:00)
    "765b4ab443051d286bdbb1c19cd7dc86b0792dce",  # 3.3.2 (2024-01-17 13:19:20+00:00)
    "54c4fb1d6a96ac3007c947bf310c8bcf94a862be",  # 3.3.1 (2023-04-20 11:55:19+00:00) split natives, with WoA natives
    "ea4973ebc9eadf059f30f0958c89f330898bff51",  # 3.2.2 (2019-07-04 14:41:05+00:00) will be patched, missing tinyfd
    "235fc413bc4c76b269c207f7bca6464f1e1f1d80",  # 3.2.1 (2019-02-13 16:12:08+00:00)
    "deb1a436d806413207350735a00e04b54d113916",  # 3.1.6 (2018-10-18 14:46:12+00:00)
    "3e47f0f742fb759401754769fa59c508fd8fda75",  # 3.1.2 (2018-06-21 12:57:11+00:00)
    "a3f254df5a63a0a1635755733022029e8cfae1b3",  # 2.9.4-nightly-20150209 (2016-12-20 14:05:34+00:00)
    "879be09c0bd0d4bafc2ea4ea3d2ab8607a0d976c",  # 2.9.3 (2015-01-30 11:58:24+00:00)
    "8d4951d00253dfaa36a0faf1c8be541431861c30",  # 2.9.1 (2014-05-22 14:44:33+00:00)
    "cf58c9f92fed06cb041a7244c6b4b667e6d544cc",  # 2.9.1-nightly-20131120 (2013-12-06 13:55:34+00:00)
    "27dcadcba29a1a7127880ca1a77efa9ece866f24",  # 2.9.0 (2013-09-06 12:31:58+00:00)
]

# LWJGL versions we def. don't want!
BAD_VARIANTS = [
    "4d34bbfc9b9944fc048c2da6b251b26040ea610e",  # 3.4.3 (2026-08-25 12:53:43+00:00)
    "941b1e03fb28e63748fbcc988b051cee73ee586b",  # 3.4.3 (2026-09-08 13:04:44+00:00) no lwjgl-spng
    "8ba8287872295c37a70f7fab2a4febd6a98710bc",  # 3.4.3 (2026-09-04 11:54:52+00:00) no lwjgl-spng
    "b510ab8669cd8b031298f171aa810c7d3e7acb8f",  # 3.4.3 (2026-08-25 12:53:43+00:00) no lwjgl-spng
    "17754e4d1045947c3b99d22b9db7e75bfb6d252a",  # 3.4.2 (2026-08-17 11:46:16+00:00) removed tinyfd
    "99e4af884d970ab4f137b6191727f4cf8b78896c",  # 3.4.1 (2026-02-17 12:42:24+00:00) before vulkan
    "528834ad9c726ace71df4d152d77b695e9ab7a29",  # 3.4.1 (2026-04-07 11:52:43+00:00) vulkan, has significant performance regressions
    "528202160cf3e8c1e04d14f80cb0b2917c09165a",  # 3.4.1 (2026-06-30 12:45:43+00:00)
    "6f32ef730d05562ede7db0b845b72ea16dd239d5",  # 3.3.3 (2024-05-29 12:04:43+00:00) missing os rule for freetype natives-macos-patch
    "8a9b08f11271eb4de3b50e5d069949500b2c7bc1",  # 3.3.3 (2024-04-03 11:49:39+00:00) seems to have a broken libfreetype for macOS x86_64
    "79bde9e46e9ad9accebda11e8293ed08d80dbdc3",  # 3.3.2 (2023-08-30 11:24:35+00:00) does not have lwjgl-freetype
    "8836c419f90f69a278b97d945a34af165c24ff60",  # 3.3.1 (2022-05-18 13:51:54+00:00) split natives, with workaround, replaced by 23w26a
    "3c624b94c06dbc4abae08fe6156d74abe4a2cca5",  # 3.3.1 (2022-05-04 14:41:35+00:00) we already have a nice 3.3.1
    "e1106ca765798218323b7a6d7528050260ea9d88",  # 3.3.1 (2022-05-04 14:41:35+00:00) doesn't use split natives
    "90b3d9ca01058286c033b6b7ae7f6dc370a04015",  # 3.2.2 (2022-03-31 14:53:25+00:00) only linux, windows
    "d986df9598fa2bcf4a5baab5edf044548e66d011",  # 3.2.2 (2021-12-10 03:36:38+00:00) only linux, windows
    "4b73fccb9e5264c2068bdbc26f9651429abbf21a",  # 3.2.2 (2021-08-25 14:41:57+00:00) only linux, windows
    "090cec3577ecfe438b890b2a9410ea07aa725e16",  # 3.2.2 (2021-04-07 14:04:09+00:00) only linux, windows
    "ab463e9ebc6a36abf22f2aa27b219dd372ff5069",  # 3.2.2 (2019-08-13 07:33:42+00:00) only linux, windows
    "51d8ff5a7efc949b4ad2088930e151d6b88ba616",  # 3.2.2 (2019-07-19 09:25:47+00:00) only linux, windows
    "854649a5bd1455b89117593ae82ff90c8132cacf",  # 3.2.1 (2019-04-18 11:05:19+00:00) only osx, windows
    "89fcb489261b05f622e8052fe0b588b0cfe49c24",  # 3.1.6 (2019-04-18 11:05:19+00:00) only linux
    "f04052162b50fa1433f67e1a90bc79466c4ab776",  # 2.9.0 (2013-10-21 16:34:47+00:00) only linux, windows
    "6442fc475f501fbd0fc4244fd1c38c02d9ebaf7e",  # 2.9.0 (2011-03-30 22:00:00+00:00) fine but newer variant available
]


def add_or_get_bucket(buckets, rules: Optional[MojangRules]) -> MetaVersion:
    rule_hash = None
    if rules:
        rule_hash = hash(rules.json())

    if rule_hash in buckets:
        bucket = buckets[rule_hash]
    else:
        bucket = MetaVersion(name="LWJGL", version="undetermined", uid=LWJGL_COMPONENT)
        bucket.type = "release"
        buckets[rule_hash] = bucket
    return bucket


def hash_lwjgl_version(lwjgl: MetaVersion):
    lwjgl_copy = copy.deepcopy(lwjgl)
    lwjgl_copy.release_time = None
    return hashlib.sha1(lwjgl_copy.json().encode("utf-8", "strict")).hexdigest()


def sort_libs_by_name(library):
    return library.name


LWJGLEntry = namedtuple("LWJGLEntry", ("version", "sha1"))

lwjglVersionVariants = defaultdict(list)


def add_lwjgl_version(variants, lwjgl):
    lwjgl_copy = copy.deepcopy(lwjgl)
    libraries = list(lwjgl_copy.libraries)
    libraries.sort(key=sort_libs_by_name)
    lwjgl_copy.libraries = libraries

    version = lwjgl_copy.version
    current_hash = hash_lwjgl_version(lwjgl_copy)
    found = False
    for variant in variants[version]:
        existing_hash = variant.sha1
        if current_hash == existing_hash:
            found = True
            break
    if not found:
        print("!!! New variant for LWJGL version %s" % version)
        variants[version].append(LWJGLEntry(version=lwjgl_copy, sha1=current_hash))


def remove_paths_from_lib(lib):
    if lib.downloads.artifact:
        lib.downloads.artifact.path = None
    if lib.downloads.classifiers:
        for key, value in lib.downloads.classifiers.items():
            value.path = None


def adapt_new_style_arguments(arguments):
    foo = []
    # we ignore the jvm arguments entirely.
    # grab the strings, log the complex stuff
    for arg in arguments.game:
        if isinstance(arg, str):
            if arg == "--clientId":
                continue
            if arg == "${clientid}":
                continue
            if arg == "--xuid":
                continue
            if arg == "${auth_xuid}":
                continue
            foo.append(arg)
        else:
            print("!!! Unrecognized structure in Minecraft game arguments:")
            pprint(arg)
    return " ".join(foo)


def adapt_new_style_arguments_to_traits(arguments):
    foo = []
    # we ignore the jvm arguments entirely.
    # grab the object, log the errors
    for arg in arguments.game:
        if isinstance(arg, dict):
            for rule in arg["rules"]:
                for k, v in rule["features"].items():
                    if rule["action"] == "allow" and v and k in SUPPORTED_FEATURES:
                        foo.append(f"feature:{k}")
    return foo


def adapt_new_style_jvm_arguments(arguments):
    PREFIXES = ["-XX:StackShadowPages="]

    result = []
    for arg in arguments.jvm:
        if not isinstance(arg, str):
            continue

        if not any(arg.startswith(x) for x in PREFIXES):
            continue

        result.append(arg)

    return result


def is_macos_only(rules: Optional[MojangRules]):
    allows_osx = False
    allows_all = False
    # print("Considering", specifier, "rules", rules)
    if rules:
        for rule in rules:
            if rule.action == "allow" and rule.os and rule.os.name == "osx":
                allows_osx = True
            if rule.action == "allow" and not rule.os:
                allows_all = True
        if allows_osx and not allows_all:
            return True
    return False


# Mojang gates architecture specific natives *only* behind the generic OS rule (for
# example the "natives-macos-arm64" classifier is only allowed when the OS is "osx").
ARCH_NATIVE_OS = {
    "macos-arm64": "osx-arm64",
    "macos-aarch64": "osx-arm64",
    "windows-arm64": "windows-arm64",
    "windows-aarch64": "windows-arm64",
    "linux-arm64": "linux-arm64",
    "linux-aarch64": "linux-arm64",
    "linux-arm32": "linux-arm32",
    "linux-aarch32": "linux-arm32",
    "linux-riscv64": "linux-riscv64",
}

GENERIC_OS = {
    "osx-arm64": "osx",
    "windows-arm64": "windows",
    "linux-arm64": "linux",
    "linux-arm32": "linux",
    "linux-riscv64": "linux",
}


def remove_allow_rule(lib: Library, os_name: str) -> None:
    if not lib.rules:
        return
    lib.rules.__root__ = [
        rule
        for rule in lib.rules
        if not (
            rule.action == "allow" and rule.os is not None and rule.os.name == os_name
        )
    ]


def allow_arch_native(lib: Library) -> None:
    if not lib.name:
        return

    candidates = [lib.name.artifact]
    if lib.name.classifier:
        candidates.append(lib.name.classifier)
    native_name = "-".join(candidates)

    allowed: List[Optional[str]] = []
    disallowed: List[str] = []
    if lib.rules:
        for rule in lib.rules:
            if rule.action == "allow" and rule.os is None:
                return
            if rule.os is None:
                continue
            if rule.action == "allow":
                allowed.append(rule.os.name)
            else:
                disallowed.append(rule.os.name)

    for native, os_name in ARCH_NATIVE_OS.items():
        if native not in native_name:
            continue
        generic = GENERIC_OS[os_name]
        if os_name in disallowed or generic not in allowed:
            continue

        # Restrict the native to its architecture to not make people on intel macs download both architectures
        remove_allow_rule(lib, generic)

        if os_name not in allowed:
            rule = MojangRule(action="allow", os=OSRule(name=os_name))
            if lib.rules is None:
                lib.rules = MojangRules(__root__=[rule])
            else:
                lib.rules.__root__.append(rule)


def patch_library(lib: Library, patches: LibraryPatches) -> List[Library]:
    to_patch = [lib]

    new_libraries = []
    while to_patch:
        target = to_patch.pop(0)

        for patch in patches:
            if patch.applies(target):
                if patch.override:
                    target.merge(patch.override)

                if patch.additionalLibraries:
                    additional_copy = copy.deepcopy(patch.additionalLibraries)
                    new_libraries += list(dict.fromkeys(additional_copy))
                    if patch.patchAdditionalLibraries:
                        to_patch += additional_copy

        allow_arch_native(target)

    return new_libraries


def process_single_variant(lwjgl_variant: MetaVersion, patches: LibraryPatches):
    lwjgl_version = lwjgl_variant.version
    v = copy.deepcopy(lwjgl_variant)

    new_libraries = []
    for lib in v.libraries:
        new_libraries += patch_library(lib, patches)
    v.libraries += list(dict.fromkeys(new_libraries))
    v.libraries = filter_downloadable_libraries(v.libraries)

    if lwjgl_version[0] == "2":
        filename = os.path.join(LAUNCHER_DIR, LWJGL_COMPONENT, f"{lwjgl_version}.json")

        v.name = "LWJGL 2"
        v.uid = LWJGL_COMPONENT
        v.conflicts = [Dependency(uid=LWJGL3_COMPONENT)]
    elif lwjgl_version[0] == "3":
        filename = os.path.join(LAUNCHER_DIR, LWJGL3_COMPONENT, f"{lwjgl_version}.json")

        v.name = "LWJGL 3"
        v.uid = LWJGL3_COMPONENT
        v.conflicts = [Dependency(uid=LWJGL_COMPONENT)]
        # remove jutils and jinput from LWJGL 3
        # this is a dependency that Mojang kept in, but doesn't belong there anymore
        filtered_libraries = list(
            filter(lambda l: l.name.artifact not in ["jutils", "jinput"], v.libraries)
        )
        v.libraries = filtered_libraries
    else:
        raise Exception("LWJGL version not recognized: %s" % v.version)

    v.volatile = True
    v.order = -1
    good = True
    for lib in v.libraries:
        # skip libraries without natives or that we patched
        if not lib.natives or lib in new_libraries:
            continue
        checked_dict = {"linux", "windows", "osx"}
        if not checked_dict.issubset(lib.natives.keys()):
            print("Missing system classifier!", v.version, lib.name, lib.natives.keys())
            good = False
            break
        if lib.downloads:
            for entry in checked_dict:
                baked_entry = lib.natives[entry]
                if baked_entry not in lib.downloads.classifiers:
                    print(
                        "Missing download for classifier!",
                        v.version,
                        lib.name,
                        baked_entry,
                        lib.downloads.classifiers.keys(),
                    )
                    good = False
                    break
    if good:
        v.write(filename)
    else:
        print("Skipped LWJGL", v.version)


def lib_is_split_native(lib: Library) -> bool:
    if lib.name.classifier and lib.name.classifier.startswith("natives-"):
        return True
    return False


def filter_downloadable_libraries(libraries: List[Library]) -> List[Library]:
    downloadable = []
    for lib in libraries:
        has_downloads = lib.downloads and (
            lib.downloads.artifact is not None or lib.downloads.classifiers
        )
        if has_downloads or lib.url is not None:
            downloadable.append(lib)
        else:
            print("Skipping library without downloads:", lib.name)
    return downloadable


def version_has_split_natives(v: MojangVersion) -> bool:
    for lib in v.libraries:
        if lib_is_split_native(lib):
            return True
    return False


def main():
    # get the local version list
    override_index = LegacyOverrideIndex.parse_file(STATIC_OVERRIDES_FILE)
    legacy_services = LegacyServices.parse_file(STATIC_LEGACY_SERVICES_FILE)
    library_patches = LibraryPatches.parse_file(LIBRARY_PATCHES_FILE)

    found_any_lwjgl3 = False

    for filename in os.listdir(os.path.join(UPSTREAM_DIR, VERSIONS_DIR)):
        input_file = os.path.join(UPSTREAM_DIR, VERSIONS_DIR, filename)
        if not input_file.endswith(".json"):
            # skip non JSON files
            continue
        print("Processing", filename)
        mojang_version = MojangVersion.parse_file(input_file)
        v = mojang_version.to_meta_version(
            "Minecraft", MINECRAFT_COMPONENT, mojang_version.id
        )

        libs_minecraft = []
        new_libs_minecraft = []
        is_lwjgl_3 = False
        has_split_natives = version_has_split_natives(v)
        buckets = {}

        for lib in v.libraries:
            specifier = lib.name

            # generic fixes
            remove_paths_from_lib(lib)

            if APPLY_SPLIT_NATIVES_WORKAROUND and lib_is_split_native(lib):
                # merge classifier into artifact name to workaround bug in launcher
                specifier.artifact += f"-{specifier.classifier}"
                specifier.classifier = None

            if specifier.is_lwjgl():
                if has_split_natives:  # implies lwjgl3
                    bucket = add_or_get_bucket(buckets, None)
                    is_lwjgl_3 = True
                    found_any_lwjgl3 = True
                    bucket.version = specifier.version
                    if not bucket.libraries:
                        bucket.libraries = []
                    bucket.libraries.append(lib)
                    bucket.release_time = v.release_time
                else:
                    rules = None
                    if lib.rules:
                        rules = lib.rules
                        lib.rules = None
                    if is_macos_only(rules):
                        print(
                            "Candidate library ",
                            specifier,
                            " is only for macOS and is therefore ignored.",
                        )
                        continue
                    bucket = add_or_get_bucket(buckets, rules)
                    if (
                        specifier.group == "org.lwjgl.lwjgl"
                        and specifier.artifact == "lwjgl"
                    ):
                        bucket.version = specifier.version
                    if specifier.group == "org.lwjgl" and specifier.artifact == "lwjgl":
                        is_lwjgl_3 = True
                        found_any_lwjgl3 = True
                        bucket.version = specifier.version
                    if not bucket.libraries:
                        bucket.libraries = []
                    bucket.libraries.append(lib)
                    bucket.release_time = v.release_time
            # FIXME: workaround for insane log4j nonsense from December 2021. Probably needs adjustment.
            elif lib.name.is_log4j():
                version_override, maven_override = map_log4j_artifact(lib.name)

                if version_override and maven_override:
                    if version_override not in LOG4J_HASHES:
                        raise Exception(
                            "ERROR: unhandled log4j version (overriden) %s!"
                            % version_override
                        )

                    if lib.name.artifact not in LOG4J_HASHES[version_override]:
                        raise Exception(
                            "ERROR: unhandled log4j artifact %s!" % lib.name.artifact
                        )

                    replacement_name = GradleSpecifier(
                        "org.apache.logging.log4j", lib.name.artifact, version_override
                    )
                    artifact = MojangArtifact(
                        url=maven_override % (replacement_name.path()),
                        sha1=LOG4J_HASHES[version_override][lib.name.artifact]["sha1"],
                        size=LOG4J_HASHES[version_override][lib.name.artifact]["size"],
                    )

                    libs_minecraft.append(
                        Library(
                            name=replacement_name,
                            downloads=MojangLibraryDownloads(artifact=artifact),
                        )
                    )
                else:
                    libs_minecraft.append(lib)
            else:
                new_libs_minecraft += patch_library(lib, library_patches)
                libs_minecraft.append(lib)
        if len(buckets) == 1:
            for key in buckets:
                lwjgl = buckets[key]
                lwjgl.libraries = sorted(lwjgl.libraries, key=attrgetter("name"))
                add_lwjgl_version(lwjglVersionVariants, lwjgl)
                print("Found only candidate LWJGL", lwjgl.version, key)
        else:
            # multiple buckets for LWJGL. [None] is common to all, other keys are for different sets of rules
            for key in buckets:
                if key is None:
                    continue
                lwjgl = buckets[key]
                if None in buckets:
                    lwjgl.libraries = sorted(
                        lwjgl.libraries + buckets[None].libraries,
                        key=attrgetter("name"),
                    )
                else:
                    lwjgl.libraries = sorted(lwjgl.libraries, key=attrgetter("name"))
                add_lwjgl_version(lwjglVersionVariants, lwjgl)
                print("Found candidate LWJGL", lwjgl.version, key)
            # remove the common bucket...
            if None in buckets:
                del buckets[None]
        v.libraries = filter_downloadable_libraries(
            libs_minecraft + list(dict.fromkeys(new_libs_minecraft))
        )

        if is_lwjgl_3:
            lwjgl_dependency = Dependency(uid=LWJGL3_COMPONENT)
        else:
            lwjgl_dependency = Dependency(uid=LWJGL_COMPONENT)
        if len(buckets) == 1:
            suggested_version = next(iter(buckets.values())).version
            if is_lwjgl_3:
                lwjgl_dependency.suggests = suggested_version
            else:
                lwjgl_dependency.suggests = "2.9.4-nightly-20150209"
        else:
            bad_versions = {"3.1.6", "3.2.1"}
            our_versions = set()

            for lwjgl in iter(buckets.values()):
                our_versions = our_versions.union({lwjgl.version})

            if our_versions == bad_versions:
                print("Found broken 3.1.6/3.2.1 combo, forcing LWJGL to 3.2.1")
                suggested_version = "3.2.1"
                lwjgl_dependency.suggests = suggested_version
            else:
                raise Exception(
                    "ERROR: cannot determine single suggested LWJGL version in %s"
                    % mojang_version.id
                )

        # if it uses LWJGL 3, add the trait that enables starting on first thread on macOS
        if is_lwjgl_3:
            if not v.additional_traits:
                v.additional_traits = []
            v.additional_traits.append("FirstThreadOnMacOS")
        v.requires = [lwjgl_dependency]
        v.order = -2
        # process 1.13 arguments into previous version
        if not mojang_version.minecraft_arguments and mojang_version.arguments:
            v.minecraft_arguments = adapt_new_style_arguments(mojang_version.arguments)
            if not v.additional_traits:
                v.additional_traits = []
            v.additional_traits.extend(
                adapt_new_style_arguments_to_traits(mojang_version.arguments)
            )
            if not v.additional_jvm_args:
                v.additional_jvm_args = []
            v.additional_jvm_args.extend(
                adapt_new_style_jvm_arguments(mojang_version.arguments)
            )
            # NOTE(2026-11-17): Mitigate Java4Shell https://calif.io/java4shell
            # See FabricMC announcement: https://discord.com/channels/507304429255393322/507304986921664533/1572375335331303548
            # And Mitigation section here: https://access.redhat.com/security/vulnerabilities/RHSB-2026-018
            if max(v.compatible_java_majors) >= 17:
                v.additional_jvm_args.extend(
                    ["-XX:+UnlockDiagnosticVMOptions", "-XX:-UseBASE64Intrinsics"]
                )
        out_filename = os.path.join(
            LAUNCHER_DIR, MINECRAFT_COMPONENT, f"{v.version}.json"
        )
        if v.version in override_index.versions:
            override = override_index.versions[v.version]
            override.apply_onto_meta_version(v)
        if v.version in legacy_services:
            if v.additional_traits == None:
                v.additional_traits = []
            v.additional_traits.append("legacyServices")

        # 13w16a-13w23a require legacyLaunch and those + 13w23b require texturepacks
        if re.match(r"13w[1,2]\d[a-c]", v.version) and 16 <= int(v.version[3:-1]) <= 23:
            if v.additional_traits == None:
                v.additional_traits = []
            if v.version != "13w23b":
                v.additional_traits.append("legacyLaunch")
                v.additional_traits.append("noapplet")
            v.additional_traits.append("texturepacks")

        v.write(out_filename)

    for lwjglVersionVariant in lwjglVersionVariants:
        decided_variant = None
        passed_variants = 0
        unknown_variants = 0
        print(
            "%d variant(s) for LWJGL %s:"
            % (len(lwjglVersionVariants[lwjglVersionVariant]), lwjglVersionVariant)
        )

        for variant in lwjglVersionVariants[lwjglVersionVariant]:
            if variant.sha1 in BAD_VARIANTS:
                print("Variant %s ignored because it's marked as bad." % variant.sha1)
                continue
            if variant.sha1 in PASS_VARIANTS:
                print("Variant %s accepted." % variant.sha1)
                decided_variant = variant
                passed_variants += 1
                continue
            # print natives classifiers to decide which variant to use
            n = [
                x.natives.keys()
                for x in variant.version.libraries
                if x.natives is not None
            ]
            print(n)

            print(
                f'    "{variant.sha1}",  # {lwjglVersionVariant} ({variant.version.release_time})'
            )
            unknown_variants += 1
        print("")

        if decided_variant and passed_variants == 1 and unknown_variants == 0:
            process_single_variant(decided_variant.version, library_patches)
        else:
            raise Exception(
                "No variant decided for version %s out of %d possible ones and %d unknown ones."
                % (lwjglVersionVariant, passed_variants, unknown_variants)
            )

    lwjgl_package = MetaPackage(uid=LWJGL_COMPONENT, name="LWJGL 2")
    lwjgl_package.write(os.path.join(LAUNCHER_DIR, LWJGL_COMPONENT, "package.json"))

    if found_any_lwjgl3:
        lwjgl_package = MetaPackage(uid=LWJGL3_COMPONENT, name="LWJGL 3")
        lwjgl_package.write(
            os.path.join(LAUNCHER_DIR, LWJGL3_COMPONENT, "package.json")
        )

    mojang_index = MojangIndexWrap(
        MojangIndex.parse_file(os.path.join(UPSTREAM_DIR, VERSION_MANIFEST_FILE))
    )

    minecraft_package = MetaPackage(uid=MINECRAFT_COMPONENT, name="Minecraft")
    minecraft_package.recommended = [mojang_index.latest.release]
    minecraft_package.write(
        os.path.join(LAUNCHER_DIR, MINECRAFT_COMPONENT, "package.json")
    )


if __name__ == "__main__":
    main()
