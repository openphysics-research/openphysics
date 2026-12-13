import "./shell.css";
import "./home.css";
import "./diff.css";
import "./review.css";
import { createSharingHome, relativeDate } from "./home";
import { operationGlyph } from "./icons";
import { createSharingDiff } from "./diff";
import { installSharingReview } from "./review";
import { sharingFieldLabel } from "../../sharingModel";

installSharingReview();
Object.assign(window, { OPSharing: { createSharingHome, createSharingDiff, operationGlyph, relativeDate, sharingFieldLabel } });
