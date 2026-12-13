(
Catch[
  With[{codexTempRoots = Quiet[Check[With[{t = AbsoluteFileName[$TemporaryDirectory]}, If[StringQ[t] && t === Environment["OPENPHYSICS_WOLFRAM_TEMP"] && StringStartsQ[t, "/openphysics-probe/project/.openphysics/.wolfram-runtime" <> $PathnameSeparator], {t}, {}]], {}]], codexPacletRoots = Quiet[Check[With[{p = AbsoluteFileName[$UserBasePacletsDirectory]}, If[StringQ[p], {p}, {}]], {}]]},
With[{codexDeny = Function[{codexArg, codexRoots},
      AnyTrue[If[ListQ[codexArg], codexArg, {codexArg}],
        Function[codexItem,
          Module[{codexSpec, codexRelative, codexExpanded, codexParts, codexDepth, codexResolved, codexCwd, codexName},
            codexSpec = Which[
              StringQ[codexItem], codexItem,
              MatchQ[codexItem, File[_String]], First[codexItem],
              True, $Failed
            ];
            Which[
              MatchQ[codexItem, _URL], True,
              MatchQ[codexItem, OutputStream[__]], False,
              codexSpec === $Failed, True,
              codexItem === "stdout" || codexItem === "stderr", False,
              StringLength[codexSpec] >= 4096 || Length[ToCharacterCode[codexSpec, "UTF-8"]] >= 4096, True,
              StringStartsQ[codexSpec, "!"], True,
              StringMatchQ[codexSpec, RegularExpression["^[A-Za-z][A-Za-z0-9+.-]*://"]], True,
              MemberQ[FileNameSplit[codexSpec], ".."], True,
              True,
              codexRelative = !(StringStartsQ[codexSpec, "/"] || StringStartsQ[codexSpec, "~"]);
              codexCwd = Quiet[Check[AbsoluteFileName["."], $Failed]];
              codexParts = If[codexRelative,
                Join[{codexCwd}, DeleteCases[FileNameSplit[codexSpec], "."]],
                codexExpanded = Quiet[ExpandFileName[codexSpec]];
                If[
                StringQ[codexExpanded] && !(StringLength[codexExpanded] >= 4096 || Length[ToCharacterCode[codexExpanded, "UTF-8"]] >= 4096),
                FileNameSplit[codexExpanded], {}]];
              If[codexSpec === "" || codexParts === {} || MemberQ[codexParts, $Failed | "." | ".."],
                True,
                codexDepth = Length[codexParts];
                codexResolved = $Failed;
                While[codexDepth > 0 && codexResolved === $Failed,
                  codexResolved = If[codexRelative && codexDepth === 1, First[codexParts],
                    Quiet[Check[AbsoluteFileName[FileNameJoin[Take[codexParts, codexDepth]]], $Failed]]];
                  If[codexResolved === $Failed, codexDepth--]
                ];
                Which[
                  codexResolved === $Failed, True,
                  codexDepth < Length[codexParts] && (
                    codexName = codexParts[[codexDepth + 1]];
                    Quiet[Check[Which[codexCwd === codexResolved, FileNames[codexName],
                      codexCwd === Directory[], FileNames[codexName, codexResolved], True, $Failed], $Failed]] =!= {}), True,
                  True,
                  codexResolved = FileNameJoin[Join[{codexResolved}, Drop[codexParts, codexDepth]]];
                  !AnyTrue[codexRoots,
                    Function[codexRoot, codexResolved === codexRoot || StringStartsQ[codexResolved, codexRoot <> $PathnameSeparator]]]
                ]
              ]
            ]
          ]
        ]
      ]
    ]},
With[{codexReadDeniedQ = Function[codexArg,
      Module[{codexSpec, codexResolved},
        codexSpec = Which[
          StringQ[codexArg], codexArg,
          MatchQ[codexArg, (File | URL)[_String]], First[codexArg],
          True, $Failed
        ];
        If[codexSpec === $Failed, Return[False]];
        If[StringStartsQ[codexSpec, "!"], Return[True]];
        If[StringMatchQ[codexSpec, RegularExpression["^[A-Za-z][A-Za-z0-9+.-]*://"]], Return[True]];
        codexResolved = Quiet[Check[AbsoluteFileName[codexSpec], $Failed]];
        If[codexResolved === $Failed,
          codexResolved = Quiet[Check[AbsoluteFileName[FindFile[codexSpec]], $Failed]]];
        If[!StringQ[codexResolved], Return[True]];
        !AnyTrue[Join[{$InstallationDirectory, $BaseDirectory, "/openphysics-probe/project/calculations", "/openphysics-probe/project/code", "/openphysics-probe/project/.openphysics/record/calculations", "/openphysics-probe/project/.openphysics/record/code"}, codexPacletRoots, codexTempRoots],
          Function[codexRoot, codexResolved === codexRoot || StringStartsQ[codexResolved, codexRoot <> $PathnameSeparator]]]
      ]
    ],
  codexFrontEndCommands = Module[{root, layouts, native, paths, spellings, executable, names},
    root = Quiet[AbsoluteFileName[$InstallationDirectory]];
    If[!StringQ[root], Return[<||>]];
    layouts = Map[Function[name, Switch[$OperatingSystem,
      "Unix", {{"SystemFiles","FrontEnd","Binaries",$SystemID,name},
               {{"Executables",name},{"Executables",ToLowerCase[name]}}},
      "MacOSX", {{"MacOS",name}, {}},
      "Windows", {{name <> ".exe"}, {}}, _, Nothing]], {"Mathematica", "WolframNB"}];
    layouts = Map[{FileNameJoin[Prepend[First[#],root]], Last[#]} &, layouts];
    layouts = Select[layouts,
      FileType[First[#]] === File && Quiet[AbsoluteFileName[First[#]]] === First[#] &];
    If[layouts === {}, Return[<||>]];
    {native, paths} = First[layouts];
    paths = Prepend[FileNameJoin[Prepend[#,root]] & /@ paths, native];
    paths = Select[paths, FileType[#] === File && Quiet[AbsoluteFileName[#]] === # &];
    spellings[p_] := Join[
      If[StringMatchQ[p, RegularExpression["[A-Za-z0-9_./:+@=,-]+"]], {p}, {}],
      If[$OperatingSystem =!= "Windows" && StringFreeQ[p,"'"], {"'" <> p <> "'"}, {}],
      If[StringMatchQ[p, RegularExpression["[ A-Za-z0-9_./:\\\\+@=,-]+"]], {"\"" <> p <> "\""}, {}]];
    If[spellings[native] === {} || spellings[root] === {}, Return[<||>]];
    executable = First[spellings[native]] <>
      If[$OperatingSystem === "Unix", " -topDirectory " <> First[spellings[root]], ""];
    names = Flatten[spellings /@ paths];
    Association[Flatten[Table[(name <> flags) -> (executable <> flags),
      {name, names}, {flags, {"", " -mathlink -server -noSplashScreen",
                             " -mathlink -server -noSplashScreen -platform offscreen"}}]]]
  ],
  codexWriteDeniedQ = Function[a, codexDeny[a, Join[{"/openphysics-probe/project/calculations", "/openphysics-probe/project/code", "/openphysics-probe/project/.openphysics/record/calculations", "/openphysics-probe/project/.openphysics/record/code"}, codexTempRoots]]],
  codexStaleDirectoryQ = Function[a, Directory[] =!= Quiet[AbsoluteFileName["."]] && AnyTrue[If[ListQ[a], a, {a}], Function[item, With[{p = If[MatchQ[item, File[_String]], First[item], item]}, StringQ[p] && !(StringStartsQ[p, "/" | "~"])]]]],
  codexTempDeniedQ = Function[{a, allowRoot}, !StringQ[a] || !AnyTrue[codexTempRoots, Function[r, (allowRoot && a === r) || (StringStartsQ[a, r <> $PathnameSeparator] && (allowRoot || Quiet[AbsoluteFileName[a]] =!= r))]] || codexDeny[a, codexTempRoots]],
  codexCommandQ = Function[a, MatchQ[a, _String | File[_String]] && StringStartsQ[If[StringQ[a], a, First[a]], "!"]]},
With[{codexArchiveSourceAllowedQ = Function[archiveInput, Module[{pending, path, real, children, tag},
    Catch[
      pending = If[ListQ[archiveInput], archiveInput, {archiveInput}];
      While[pending =!= {},
        pending = Flatten[Map[Function[item,
          path = Replace[item, Rule[_String, value_] :> value];
          path = Replace[path, File[s_String] :> s];
          If[!StringQ[path] || codexReadDeniedQ[path], Throw[False, tag]];
          real = AbsoluteFileName[path];
          If[DirectoryQ[real],
            If[ExpandFileName[path] =!= real, Throw[False, tag]];
            children = Quiet[Check[FileNames[{"*", ".*"}, real, 1], $Failed]];
            If[!MatchQ[children, {___String}], Throw[False, tag]];
            Select[DeleteDuplicates[children],
              !StringEndsQ[#, ($PathnameSeparator <> ".") | ($PathnameSeparator <> "..")] &],
            If[FileType[real] =!= File || Quiet[AbsoluteFileName[FindFile[path]]] =!= real,
              Throw[False, tag]];
            {}
          ]
        ], pending], 1]
      ]; True, tag]
  ]]},
  Options[CreateArchive];
  Internal`InheritedBlock[{BinaryRead, BinaryReadList, BinaryWrite, CopyDirectory, CopyFile, CreateArchive, CreateDirectory, CreateFile, CreateTemporary, DeleteDirectory, DeleteFile, DumpGet, DumpSave, Encode, Export, FilePrint, Find, FindList, Get, Import, Needs, OpenAppend, OpenRead, OpenWrite, Put, PutAppend, Read, ReadByteArray, ReadList, ReadString, RenameFile, Save, Skip, Write, WriteLine, WriteString, LinkLaunch},
    Unprotect[BinaryRead, BinaryReadList, BinaryWrite, CopyDirectory, CopyFile, CreateArchive, CreateDirectory, CreateFile, CreateTemporary, DeleteDirectory, DeleteFile, DumpGet, DumpSave, Encode, Export, FilePrint, Find, FindList, Get, Import, Needs, OpenAppend, OpenRead, OpenWrite, Put, PutAppend, Read, ReadByteArray, ReadList, ReadString, RenameFile, Save, Skip, Write, WriteLine, WriteString, LinkLaunch];
    PrependTo[DownValues[BinaryRead],
      HoldPattern[BinaryRead[codexFirst_, codexRest___]] :>
        Throw[{"BinaryRead", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[BinaryReadList],
      HoldPattern[BinaryReadList[codexFirst_, codexRest___]] :>
        Throw[{"BinaryReadList", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[FilePrint],
      HoldPattern[FilePrint[codexFirst_, codexRest___]] :>
        Throw[{"FilePrint", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[FindList],
      HoldPattern[FindList[codexFirst_, codexRest___]] :>
        Throw[{"FindList", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[Import],
      HoldPattern[Import[codexFirst_, codexRest___]] :>
        Throw[{"Import", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[OpenRead],
      HoldPattern[OpenRead[codexFirst_, codexRest___]] :>
        Throw[{"OpenRead", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[Read],
      HoldPattern[Read[codexFirst_, codexRest___]] :>
        Throw[{"Read", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[ReadList],
      HoldPattern[ReadList[codexFirst_, codexRest___]] :>
        Throw[{"ReadList", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[ReadString],
      HoldPattern[ReadString[codexFirst_, codexRest___]] :>
        Throw[{"ReadString", codexFirst}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[BinaryWrite],
      HoldPattern[BinaryWrite[codexFirst_, codexRest___]] :>
        Throw[{"BinaryWrite", codexFirst}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[BinaryWrite],
      HoldPattern[BinaryWrite[]] :> Throw[{"BinaryWrite"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[CopyDirectory],
      HoldPattern[CopyDirectory[codexSource_, codexTarget_, codexRest___]] :>
        Throw[{"CopyDirectory", codexSource, codexTarget}, "OpenPhysicsSandbox"] /; (codexStaleDirectoryQ[{codexSource, codexTarget}] || codexReadDeniedQ[codexSource] || codexWriteDeniedQ[codexTarget])
    ];
    PrependTo[DownValues[CopyFile],
      HoldPattern[CopyFile[codexSource_, codexTarget_, codexRest___]] :>
        Throw[{"CopyFile", codexSource, codexTarget}, "OpenPhysicsSandbox"] /; (codexStaleDirectoryQ[{codexSource, codexTarget}] || codexReadDeniedQ[codexSource] || codexWriteDeniedQ[codexTarget])
    ];
    PrependTo[DownValues[CreateArchive],
      HoldPattern[CreateArchive[source_, args___]] :>
        With[{rest = {args}},
          Throw[{"CreateArchive", source,
            If[rest === {} || MatchQ[First[rest], _Rule | {___Rule}], Directory[], First[rest]]},
            "OpenPhysicsSandbox"]] /; !TrueQ[Quiet[Check[
          Module[{rest = {args}, dest = Directory[]},
            If[rest =!= {} && !MatchQ[First[rest], _Rule | {___Rule}],
              dest = Replace[First[rest], File[p_String] :> p]; rest = Rest[rest]];
            AbsoluteFileName["."] === Directory[] && StringQ[dest] && dest =!= "" &&
              !codexWriteDeniedQ[dest] && !codexWriteDeniedQ[ExpandFileName[dest]] &&
              AllTrue[Flatten[rest], MatchQ[#,
                (CreateIntermediateDirectories | OverwriteTarget | CompressionLevel | "FollowSymlinks") -> _] &] &&
              codexArchiveSourceAllowedQ[source]
          ], False]]]
    ];
    PrependTo[DownValues[CreateDirectory],
      HoldPattern[CreateDirectory[codexFirst_, codexRest___]] :>
        Throw[{"CreateDirectory", codexFirst}, "OpenPhysicsSandbox"] /; !MatchQ[{codexFirst, codexRest}, {(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...}] && (MatchQ[codexFirst, (_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...})] || codexStaleDirectoryQ[codexFirst] || codexWriteDeniedQ[codexFirst])
    ];
    PrependTo[DownValues[CreateDirectory],
      HoldPattern[CreateDirectory[(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...]] :> Throw[{"CreateDirectory", If[codexTempDeniedQ[$TemporaryDirectory, True], $TemporaryDirectory, $TemporaryPrefix], OpenPhysicsCapture`setting[If[codexTempDeniedQ[$TemporaryDirectory, True], "directory", "prefix"]]}, "OpenPhysicsSandbox"] /; (codexTempDeniedQ[$TemporaryDirectory, True] || codexTempDeniedQ[$TemporaryPrefix, False])
    ];
    PrependTo[DownValues[CreateFile],
      HoldPattern[CreateFile[codexFirst_, codexRest___]] :>
        Throw[{"CreateFile", codexFirst}, "OpenPhysicsSandbox"] /; !MatchQ[{codexFirst, codexRest}, {(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...}] && (MatchQ[codexFirst, (_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...})] || codexStaleDirectoryQ[codexFirst] || codexWriteDeniedQ[codexFirst])
    ];
    PrependTo[DownValues[CreateFile],
      HoldPattern[CreateFile[(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...]] :> Throw[{"CreateFile", If[codexTempDeniedQ[$TemporaryDirectory, True], $TemporaryDirectory, $TemporaryPrefix], OpenPhysicsCapture`setting[If[codexTempDeniedQ[$TemporaryDirectory, True], "directory", "prefix"]]}, "OpenPhysicsSandbox"] /; (codexTempDeniedQ[$TemporaryDirectory, True] || codexTempDeniedQ[$TemporaryPrefix, False])
    ];
    PrependTo[DownValues[CreateTemporary],
      HoldPattern[CreateTemporary[codexFirst_, codexRest___]] :>
        Throw[{"CreateTemporary", codexFirst}, "OpenPhysicsSandbox"] /; !MatchQ[{codexFirst, codexRest}, {(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...}] && (MatchQ[codexFirst, (_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...})] || codexWriteDeniedQ[codexFirst])
    ];
    PrependTo[DownValues[CreateTemporary],
      HoldPattern[CreateTemporary[(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...]] :> Throw[{"CreateTemporary", If[codexTempDeniedQ[$TemporaryDirectory, True], $TemporaryDirectory, $TemporaryPrefix], OpenPhysicsCapture`setting[If[codexTempDeniedQ[$TemporaryDirectory, True], "directory", "prefix"]]}, "OpenPhysicsSandbox"] /; (codexTempDeniedQ[$TemporaryDirectory, True] || codexTempDeniedQ[$TemporaryPrefix, False])
    ];
    PrependTo[DownValues[DeleteDirectory],
      HoldPattern[DeleteDirectory[codexFirst_, codexRest___]] :>
        Throw[{"DeleteDirectory", codexFirst}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[DeleteDirectory],
      HoldPattern[DeleteDirectory[]] :> Throw[{"DeleteDirectory"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[DeleteFile],
      HoldPattern[DeleteFile[codexFirst_, codexRest___]] :>
        Throw[{"DeleteFile", codexFirst}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[DeleteFile],
      HoldPattern[DeleteFile[]] :> Throw[{"DeleteFile"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[DumpSave],
      HoldPattern[DumpSave[codexFirst_, codexRest___]] :>
        Throw[{"DumpSave", codexFirst}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[DumpSave],
      HoldPattern[DumpSave[]] :> Throw[{"DumpSave"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[Encode],
      HoldPattern[Encode[codexSource_, codexTarget_, codexRest___]] :>
        Throw[{"Encode", codexSource, codexTarget}, "OpenPhysicsSandbox"] /; (codexStaleDirectoryQ[{codexSource, codexTarget}] || codexReadDeniedQ[codexSource] || codexWriteDeniedQ[codexTarget])
    ];
    PrependTo[DownValues[Export],
      HoldPattern[Export[codexFirst_, codexRest___]] :>
        Throw[{"Export", codexFirst}, "OpenPhysicsSandbox"] /; codexStaleDirectoryQ[codexFirst] || codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[Export],
      HoldPattern[Export[]] :> Throw[{"Export"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[OpenAppend],
      HoldPattern[OpenAppend[codexFirst_, codexRest___]] :>
        Throw[{"OpenAppend", codexFirst}, "OpenPhysicsSandbox"] /; !MatchQ[{codexFirst, codexRest}, {(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...}] && (MatchQ[codexFirst, (_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...})] || codexWriteDeniedQ[codexFirst])
    ];
    PrependTo[DownValues[OpenAppend],
      HoldPattern[OpenAppend[(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...]] :> Throw[{"OpenAppend", If[codexTempDeniedQ[$TemporaryDirectory, True], $TemporaryDirectory, $TemporaryPrefix], OpenPhysicsCapture`setting[If[codexTempDeniedQ[$TemporaryDirectory, True], "directory", "prefix"]]}, "OpenPhysicsSandbox"] /; (codexTempDeniedQ[$TemporaryDirectory, True] || codexTempDeniedQ[$TemporaryPrefix, False])
    ];
    PrependTo[DownValues[OpenWrite],
      HoldPattern[OpenWrite[codexFirst_, codexRest___]] :>
        Throw[{"OpenWrite", codexFirst}, "OpenPhysicsSandbox"] /; !MatchQ[{codexFirst, codexRest}, {(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...}] && (MatchQ[codexFirst, (_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...})] || codexWriteDeniedQ[codexFirst])
    ];
    PrependTo[DownValues[OpenWrite],
      HoldPattern[OpenWrite[(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...}) ...]] :> Throw[{"OpenWrite", If[codexTempDeniedQ[$TemporaryDirectory, True], $TemporaryDirectory, $TemporaryPrefix], OpenPhysicsCapture`setting[If[codexTempDeniedQ[$TemporaryDirectory, True], "directory", "prefix"]]}, "OpenPhysicsSandbox"] /; (codexTempDeniedQ[$TemporaryDirectory, True] || codexTempDeniedQ[$TemporaryPrefix, False])
    ];
    PrependTo[DownValues[Put],
      HoldPattern[Put[codexInit___, codexLast_]] :>
        Throw[{"Put", codexLast}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexLast]
    ];
    PrependTo[DownValues[PutAppend],
      HoldPattern[PutAppend[codexInit___, codexLast_]] :>
        Throw[{"PutAppend", codexLast}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexLast]
    ];
    PrependTo[DownValues[RenameFile],
      HoldPattern[RenameFile[codexOld_, codexNew_, codexRest___]] :>
        Throw[{"RenameFile", codexOld, codexNew}, "OpenPhysicsSandbox"] /; (codexWriteDeniedQ[codexOld] || codexWriteDeniedQ[codexNew])
    ];
    PrependTo[DownValues[Save],
      HoldPattern[Save[codexFirst_, codexRest___]] :>
        Throw[{"Save", codexFirst}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[Save],
      HoldPattern[Save[]] :> Throw[{"Save"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[Write],
      HoldPattern[Write[codexFirst_, codexRest___]] :>
        Throw[{"Write", codexFirst}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[Write],
      HoldPattern[Write[]] :> Throw[{"Write"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[WriteLine],
      HoldPattern[WriteLine[codexFirst_, codexRest___]] :>
        Throw[{"WriteLine", codexFirst}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[WriteLine],
      HoldPattern[WriteLine[]] :> Throw[{"WriteLine"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[WriteString],
      HoldPattern[WriteString[codexFirst_, codexRest___]] :>
        Throw[{"WriteString", codexFirst}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexFirst]
    ];
    PrependTo[DownValues[WriteString],
      HoldPattern[WriteString[]] :> Throw[{"WriteString"}, "OpenPhysicsSandbox"]
    ];
    PrependTo[DownValues[LinkLaunch], HoldPattern[LinkLaunch[args___]] :> With[{cmd = If[MatchQ[{args}, {_String}], Lookup[codexFrontEndCommands, StringTrim[First[{args}], " "], $Failed], $Failed]}, If[StringQ[cmd], LinkLaunch[cmd], Throw["LinkLaunch", "OpenPhysicsSandbox"]]] /; !MatchQ[{args}, {s_String /; MemberQ[Values[codexFrontEndCommands], s]}]];
    PrependTo[DownValues[DumpGet], HoldPattern[DumpGet[codexPath_, codexRest___]] :> Throw[{"DumpGet", codexPath}, "OpenPhysicsSandbox"] /; codexCommandQ[codexPath]];
    PrependTo[DownValues[Find], HoldPattern[Find[codexPath_, codexRest___]] :> Throw[{"Find", codexPath}, "OpenPhysicsSandbox"] /; codexCommandQ[codexPath]];
    PrependTo[DownValues[Get], HoldPattern[Get[codexPath_, codexRest___]] :> Throw[{"Get", codexPath}, "OpenPhysicsSandbox"] /; codexCommandQ[codexPath]];
    PrependTo[DownValues[Needs], HoldPattern[Needs[codexContext_, codexPath_]] :> Throw[{"Needs", codexPath}, "OpenPhysicsSandbox"] /; codexCommandQ[codexPath]];
    PrependTo[DownValues[ReadByteArray], HoldPattern[ReadByteArray[codexPath_, codexRest___]] :> Throw[{"ReadByteArray", codexPath}, "OpenPhysicsSandbox"] /; codexCommandQ[codexPath]];
    PrependTo[DownValues[Skip], HoldPattern[Skip[codexPath_, codexRest___]] :> Throw[{"Skip", codexPath}, "OpenPhysicsSandbox"] /; codexCommandQ[codexPath]];
    Protect[BinaryRead, BinaryReadList, BinaryWrite, CopyDirectory, CopyFile, CreateArchive, CreateDirectory, CreateFile, CreateTemporary, DeleteDirectory, DeleteFile, DumpGet, DumpSave, Encode, Export, FilePrint, Find, FindList, Get, Import, Needs, OpenAppend, OpenRead, OpenWrite, Put, PutAppend, Read, ReadByteArray, ReadList, ReadString, RenameFile, Save, Skip, Write, WriteLine, WriteString, LinkLaunch];
    Block[{
      CloudExport = Function[Null, Throw["CloudExport", "OpenPhysicsSandbox"], HoldAllComplete],
      CloudGet = Function[Null, Throw["CloudGet", "OpenPhysicsSandbox"], HoldAllComplete],
      CloudImport = Function[Null, Throw["CloudImport", "OpenPhysicsSandbox"], HoldAllComplete],
      CloudPut = Function[Null, Throw["CloudPut", "OpenPhysicsSandbox"], HoldAllComplete],
      ExternalEvaluate = Function[Null, Throw["ExternalEvaluate", "OpenPhysicsSandbox"], HoldAllComplete],
      ExtractArchive = Function[Null, Throw["ExtractArchive", "OpenPhysicsSandbox"], HoldAllComplete],
      Install = Function[Null, Throw["Install", "OpenPhysicsSandbox"], HoldAllComplete],
      JLink`InstallJava = Function[Null, Throw["JLink`InstallJava", "OpenPhysicsSandbox"], HoldAllComplete],
      JLink`ReinstallJava = Function[Null, Throw["JLink`ReinstallJava", "OpenPhysicsSandbox"], HoldAllComplete],
      OpenTemporary = Function[Null, Throw["OpenTemporary", "OpenPhysicsSandbox"], HoldAllComplete],
      Run = Function[Null, Throw["Run", "OpenPhysicsSandbox"], HoldAllComplete],
      RunProcess = Function[Null, Throw["RunProcess", "OpenPhysicsSandbox"], HoldAllComplete],
      RunThrough = Function[Null, Throw["RunThrough", "OpenPhysicsSandbox"], HoldAllComplete],
      SendMail = Function[Null, Throw["SendMail", "OpenPhysicsSandbox"], HoldAllComplete],
      SocketConnect = Function[Null, Throw["SocketConnect", "OpenPhysicsSandbox"], HoldAllComplete],
      StartExternalSession = Function[Null, Throw["StartExternalSession", "OpenPhysicsSandbox"], HoldAllComplete],
      StartProcess = Function[Null, Throw["StartProcess", "OpenPhysicsSandbox"], HoldAllComplete],
      SystemOpen = Function[Null, Throw["SystemOpen", "OpenPhysicsSandbox"], HoldAllComplete],
      URLDownload = Function[Null, Throw["URLDownload", "OpenPhysicsSandbox"], HoldAllComplete],
      URLExecute = Function[Null, Throw["URLExecute", "OpenPhysicsSandbox"], HoldAllComplete],
      URLFetch = Function[Null, Throw["URLFetch", "OpenPhysicsSandbox"], HoldAllComplete],
      URLRead = Function[Null, Throw["URLRead", "OpenPhysicsSandbox"], HoldAllComplete],
      URLSave = Function[Null, Throw["URLSave", "OpenPhysicsSandbox"], HoldAllComplete]
    },
    OpenPhysicsCapture`codexBody
  ]
  ]
]]]],
  "OpenPhysicsSandbox",
  Function[codexThrown, If[ListQ[codexThrown],
    Module[{paths = Rest[codexThrown], reason = "", targets, name = First[codexThrown]},
      If[paths =!= {} && MatchQ[Last[paths], OpenPhysicsCapture`setting[_String]],
        reason = "@" <> First[Last[paths]]; paths = Most[paths]];
      If[MemberQ[{"BinaryWrite", "CopyDirectory", "CopyFile", "CreateArchive", "CreateDirectory", "CreateFile", "CreateTemporary", "DeleteDirectory", "DeleteFile", "DumpSave", "Encode", "Export", "OpenAppend", "OpenWrite", "Put", "PutAppend", "RenameFile", "Save", "Write", "WriteLine", "WriteString"}, name] && paths =!= {},
          targets = If[MemberQ[{"CopyDirectory", "CopyFile", "CreateArchive", "Encode"}, name], Rest[paths], paths];
          If[AnyTrue[Flatten[targets] /. File[p_String] :> p,
                     StringQ[#] && MemberQ[FileNameSplit[#], ".."] &], reason = If[reason === "", "@parent", reason <> ".parent"]]];
      StringJoin["__OPENPHYSICS_SANDBOX_BLOCKED__:", ToString[First[codexThrown], InputForm], reason,
      Map[
        Function[codexRefused,
          With[{codexPathText = Which[
              StringQ[codexRefused], codexRefused,
              MatchQ[codexRefused, (File | URL)[_String]], First[codexRefused],
              ByteCount[codexRefused] > 100000, "<<" <> ToString[ByteCount[codexRefused]] <> " bytes>>",
              True, ToString[codexRefused, InputForm]]},
            ":" <> BaseEncode[StringToByteArray[
              If[StringLength[codexPathText] > 500, StringTake[codexPathText, 500] <> "\[Ellipsis]", codexPathText],
              "UTF-8"], "Base64"]]],
        paths]]],
    StringJoin["__OPENPHYSICS_SANDBOX_BLOCKED__:", ToString[codexThrown, InputForm]]]]
]
)