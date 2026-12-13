Module[{OpenPhysicsCapture`codexResult = "", OpenPhysicsCapture`codexAborted = False, OpenPhysicsCapture`codexSyntaxLine = "", OpenPhysicsCapture`codexEmitted = 0, OpenPhysicsCapture`codexDropped = 0, OpenPhysicsCapture`codexSeen = <||>, OpenPhysicsCapture`codexBusy = False, OpenPhysicsCapture`codexNames = {}, OpenPhysicsCapture`codexResultOut = "", OpenPhysicsCapture`codexIdentity = {"", "", "", "", ""}, OpenPhysicsCapture`codexEmit, OpenPhysicsCapture`codexCut, OpenPhysicsCapture`codexAdmit, OpenPhysicsCapture`codexAdmitHeld, OpenPhysicsCapture`codexFormat, OpenPhysicsCapture`codexHandler, OpenPhysicsCapture`codexPending, OpenPhysicsCapture`codexMessageMark, OpenPhysicsCapture`codexSeedInitial, OpenPhysicsCapture`codexSeedFinal, OpenPhysicsCapture`codexVersion, OpenPhysicsCapture`codexScriptText},
OpenPhysicsCapture`codexIdentity = Quiet[Map[BaseEncode[StringToByteArray[#, "UTF-8"], "Base64"] &, {ToString[$Version], ToString[$VersionNumber, InputForm], ToString[$ReleaseNumber, InputForm], ToString[$SystemID], If[Length[$CommandLine] > 0, ToString[First[$CommandLine]], ""]}]];
OpenPhysicsCapture`codexEmit = Function[{OpenPhysicsCapture`codexKind, OpenPhysicsCapture`codexText},
WriteString["stdout", "__OPENPHYSICS_CAPTURE_EVENT__" <> OpenPhysicsCapture`codexKind <> ":" <> BaseEncode[StringToByteArray[OpenPhysicsCapture`codexText, "UTF-8"], "Base64"] <> "\n"]];
OpenPhysicsCapture`codexCut = Function[OpenPhysicsCapture`codexLine,
If[StringLength[OpenPhysicsCapture`codexLine] > 500, StringTake[OpenPhysicsCapture`codexLine, 500] <> "\[Ellipsis]", OpenPhysicsCapture`codexLine]];
OpenPhysicsCapture`codexAdmit = Function[{OpenPhysicsCapture`codexKey, OpenPhysicsCapture`codexName},
With[{OpenPhysicsCapture`codexCount = Lookup[OpenPhysicsCapture`codexSeen, OpenPhysicsCapture`codexKey, 0]},
Which[
OpenPhysicsCapture`codexCount === -1, False,
OpenPhysicsCapture`codexCount === -2 || OpenPhysicsCapture`codexCount >= 3, OpenPhysicsCapture`codexDropped++; False,
MemberQ[{"FrontEndObject::notavail", "General::newsym", "General::shdw", "General::stop"}, OpenPhysicsCapture`codexName] || StringEndsQ[OpenPhysicsCapture`codexName, "::shdw"], OpenPhysicsCapture`codexSeen[OpenPhysicsCapture`codexKey] = -1; False,
OpenPhysicsCapture`codexEmitted >= 20, OpenPhysicsCapture`codexSeen[OpenPhysicsCapture`codexKey] = -2; OpenPhysicsCapture`codexDropped++; False,
True, OpenPhysicsCapture`codexSeen[OpenPhysicsCapture`codexKey] = OpenPhysicsCapture`codexCount + 1; OpenPhysicsCapture`codexEmitted++; True]], HoldRest];
OpenPhysicsCapture`codexAdmitHeld = Function[OpenPhysicsCapture`codexHeld,
Replace[OpenPhysicsCapture`codexHeld, {
Hold[Message[OpenPhysicsCapture`codexMessageName : MessageName[_, _String, ___], ___], True] :>
OpenPhysicsCapture`codexAdmit[Hold[OpenPhysicsCapture`codexMessageName], ToString[Unevaluated[OpenPhysicsCapture`codexMessageName], InputForm]],
_ :> False}], HoldFirst];
OpenPhysicsCapture`codexFormat = Function[OpenPhysicsCapture`codexHeld,
Block[{OpenPhysicsCapture`codexBusy = True},
Quiet[Replace[OpenPhysicsCapture`codexHeld, {
Hold[Message[OpenPhysicsCapture`codexMessageName : MessageName[_, OpenPhysicsCapture`codexTag_String, ___], OpenPhysicsCapture`codexArguments___], True] :>
With[{OpenPhysicsCapture`codexName = ToString[Unevaluated[OpenPhysicsCapture`codexMessageName], InputForm],
OpenPhysicsCapture`codexTemplate = If[StringQ[OpenPhysicsCapture`codexMessageName], OpenPhysicsCapture`codexMessageName, MessageName[General, OpenPhysicsCapture`codexTag]],
OpenPhysicsCapture`codexStrings = List @@ Map[
Function[OpenPhysicsCapture`codexHeldArgument,
Replace[Hold[OpenPhysicsCapture`codexHeldArgument], {
Hold[HoldForm[OpenPhysicsCapture`codexInner_] | OpenPhysicsCapture`codexInner_] :>
If[ByteCount[Unevaluated[OpenPhysicsCapture`codexInner]] > 100000,
"<<" <> ToString[ByteCount[Unevaluated[OpenPhysicsCapture`codexInner]]] <> " bytes>>",
ToString[Unevaluated[OpenPhysicsCapture`codexInner], InputForm]]}], HoldAll],
Hold[OpenPhysicsCapture`codexArguments]]},
OpenPhysicsCapture`codexEmit["m", OpenPhysicsCapture`codexCut[OpenPhysicsCapture`codexName <> ": " <>
If[StringQ[OpenPhysicsCapture`codexTemplate],
ToString[StringForm[OpenPhysicsCapture`codexTemplate, Sequence @@ OpenPhysicsCapture`codexStrings]],
StringJoin["-- Message text not found --", Map[Function[OpenPhysicsCapture`codexString, " (" <> OpenPhysicsCapture`codexString <> ")"], OpenPhysicsCapture`codexStrings]]]]]]}]]], HoldFirst];
OpenPhysicsCapture`codexHandler = Function[OpenPhysicsCapture`codexHeld,
If[Last[OpenPhysicsCapture`codexHeld] === True && !TrueQ[OpenPhysicsCapture`codexBusy] && OpenPhysicsCapture`codexAdmitHeld[OpenPhysicsCapture`codexHeld],
OpenPhysicsCapture`codexFormat[OpenPhysicsCapture`codexHeld]], HoldFirst];
OpenPhysicsCapture`codexPending[_] = None;
Quiet[
Parallel`Protected`ParallelPacketHandler[MessagePacket[OpenPhysicsCapture`codexSymbol_Symbol, OpenPhysicsCapture`codexTag_String], OpenPhysicsCapture`codexKernel_] /;
(OpenPhysicsCapture`codexPending[OpenPhysicsCapture`codexKernel] = SymbolName[Unevaluated[OpenPhysicsCapture`codexSymbol]] <> "::" <> OpenPhysicsCapture`codexTag; False) := Null;
Parallel`Protected`ParallelPacketHandler[TextPacket[OpenPhysicsCapture`codexText_String], OpenPhysicsCapture`codexKernel_] /;
(StringQ[OpenPhysicsCapture`codexPending[OpenPhysicsCapture`codexKernel]] && !StringContainsQ[OpenPhysicsCapture`codexText, OpenPhysicsCapture`codexPending[OpenPhysicsCapture`codexKernel]] && (OpenPhysicsCapture`codexPending[OpenPhysicsCapture`codexKernel] = None; False)) := Null;
Parallel`Protected`ParallelPacketHandler[TextPacket[OpenPhysicsCapture`codexText_String], OpenPhysicsCapture`codexKernel_] /;
(StringQ[OpenPhysicsCapture`codexPending[OpenPhysicsCapture`codexKernel]] && StringContainsQ[OpenPhysicsCapture`codexText, OpenPhysicsCapture`codexPending[OpenPhysicsCapture`codexKernel]]) :=
With[{OpenPhysicsCapture`codexName = OpenPhysicsCapture`codexPending[OpenPhysicsCapture`codexKernel], OpenPhysicsCapture`codexBody = StringTrim[OpenPhysicsCapture`codexText, ("\n" | "\r") ..]},
OpenPhysicsCapture`codexPending[OpenPhysicsCapture`codexKernel] = None;
If[OpenPhysicsCapture`codexAdmit[OpenPhysicsCapture`codexName, OpenPhysicsCapture`codexName],
OpenPhysicsCapture`codexEmit["m", OpenPhysicsCapture`codexCut[Parallel`Kernels`kernelString[OpenPhysicsCapture`codexKernel] <> " " <>
If[StringContainsQ[OpenPhysicsCapture`codexBody, "\n"], OpenPhysicsCapture`codexName <> ":\n" <> OpenPhysicsCapture`codexBody, StringTrim[OpenPhysicsCapture`codexBody]]]]]]
];
OpenPhysicsCapture`codexMessageMark = Length[$MessageList];
Internal`AddHandler["Message", OpenPhysicsCapture`codexHandler];
Block[{
Print = Function[Null, OpenPhysicsCapture`codexEmit["p", StringJoin[Map[Function[OpenPhysicsCapture`codexArgument, If[StringQ[OpenPhysicsCapture`codexArgument], OpenPhysicsCapture`codexArgument, ToString[OpenPhysicsCapture`codexArgument, InputForm]]], {##}]]]; Null, HoldAll],
$Messages = {}
},
    $OpenPhysicsSeed = 12345;
    OpenPhysicsCapture`codexSeedInitial = $OpenPhysicsSeed;
    OpenPhysicsCapture`codexScriptText = ByteArrayToString[BaseDecode["UHJpbnRbIm9uZSJdOwp4ID0gMzsKeF4yCg=="], "UTF-8"];
    If[StringTrim[OpenPhysicsCapture`codexScriptText] === "" || TrueQ[SyntaxQ[OpenPhysicsCapture`codexScriptText]],
      OpenPhysicsCapture`codexResult = CheckAbort[OpenPhysicsCapture`codexEvaluation, (OpenPhysicsCapture`codexAborted = True; $Aborted)],
      OpenPhysicsCapture`codexSyntaxLine = ToString[Min[StringCount[StringTake[OpenPhysicsCapture`codexScriptText, Min[SyntaxLength[OpenPhysicsCapture`codexScriptText], StringLength[OpenPhysicsCapture`codexScriptText]]], "\n"] + 1, StringCount[OpenPhysicsCapture`codexScriptText, "\n"] + 1]]
    ];
    OpenPhysicsCapture`codexSeedFinal = If[ValueQ[$OpenPhysicsSeed], $OpenPhysicsSeed, "cleared"];
    OpenPhysicsCapture`codexVersion = $Version;
  ];
OpenPhysicsCapture`codexResultOut = Block[{$Messages = {}}, OpenPhysicsCapture`codexResultText];
If[OpenPhysicsCapture`codexEmitted === 0 && OpenPhysicsCapture`codexDropped === 0,
OpenPhysicsCapture`codexNames = Select[
Cases[Drop[$MessageList, OpenPhysicsCapture`codexMessageMark], HoldForm[OpenPhysicsCapture`codexListed_] :> ToString[Unevaluated[OpenPhysicsCapture`codexListed], InputForm]],
!MemberQ[{"FrontEndObject::notavail", "General::newsym", "General::shdw", "General::stop"}, #] && !StringEndsQ[#, "::shdw"] &]];
Quiet[Internal`RemoveHandler["Message", OpenPhysicsCapture`codexHandler]];
Print["__OPENPHYSICS_CAPTURE_START__"];
Print["result:" <> BaseEncode[StringToByteArray[OpenPhysicsCapture`codexResultOut, "UTF-8"], "Base64"]];
Print["aborted:" <> BaseEncode[StringToByteArray[If[TrueQ[OpenPhysicsCapture`codexAborted], "true", "false"], "UTF-8"], "Base64"]];
Print["syntax:" <> BaseEncode[StringToByteArray[OpenPhysicsCapture`codexSyntaxLine, "UTF-8"], "Base64"]];
Print["dropped:" <> BaseEncode[StringToByteArray[ToString[OpenPhysicsCapture`codexDropped], "UTF-8"], "Base64"]];
Print["names:" <> BaseEncode[StringToByteArray[StringRiffle[OpenPhysicsCapture`codexNames, "\n"], "UTF-8"], "Base64"]];
Print["kernelVersion:" <> OpenPhysicsCapture`codexIdentity[[1]]];
Print["kernelVersionNumber:" <> OpenPhysicsCapture`codexIdentity[[2]]];
Print["kernelReleaseNumber:" <> OpenPhysicsCapture`codexIdentity[[3]]];
Print["kernelSystemId:" <> OpenPhysicsCapture`codexIdentity[[4]]];
Print["kernelCommand:" <> OpenPhysicsCapture`codexIdentity[[5]]];
  Print["version:" <> BaseEncode[StringToByteArray[ToString[OpenPhysicsCapture`codexVersion], "UTF-8"], "Base64"]];
  Print["seedInitial:" <> BaseEncode[StringToByteArray[ToString[OpenPhysicsCapture`codexSeedInitial], "UTF-8"], "Base64"]];
  Print["seedFinal:" <> BaseEncode[StringToByteArray[ToString[OpenPhysicsCapture`codexSeedFinal], "UTF-8"], "Base64"]];
  Print["__OPENPHYSICS_CAPTURE_END__"];
]