// 自動產生自docs/public-openapi.json，契約8.1.0；請勿手改。
export interface ApiError {
  detail: string;
  fields?: Array<Array<string | number>> | null;
}

export interface AssetMetadata {
  mimeType: "image/svg+xml" | "image/png" | "image/jpeg" | "image/webp";
  takenAt: string | null;
  caption: string | null;
  purpose: "group_photo";
}

export interface Author {
  personId: string | null;
  name: string;
}

export interface GroupPhoto {
  id: string;
  url: string;
  metadata: AssetMetadata;
}

export interface Home {
  assets: Array<GroupPhoto>;
}

export interface Link {
  label: string;
  url: string;
}

export interface PersonDetail {
  person: PublicPerson;
  publications: Array<PublicPublication>;
}

export interface PersonSummary {
  id: string;
  englishName: string | null;
  readonly name: string;
  readonly title: "PROFESSOR" | "PHD" | "MSC" | "BSC" | "POSTDOC" | "RESEARCH ASSISTANT" | "VISITING RESEARCHER";
  portrait: string | null;
  readonly status: "member" | "alumni";
  alumniSince: string | null;
}

export interface PublicPerson {
  id: string;
  englishName: string | null;
  readonly name: string;
  readonly title: "PROFESSOR" | "PHD" | "MSC" | "BSC" | "POSTDOC" | "RESEARCH ASSISTANT" | "VISITING RESEARCHER";
  portrait: string | null;
  readonly status: "member" | "alumni";
  alumniSince: string | null;
  bioMarkdown: string | null;
  interests: Array<string>;
  publicEmail: string | null;
  links: Array<Link>;
}

export interface PublicPublication {
  id: string;
  title: string;
  year: number;
  type: "conference" | "journal" | "workshop";
  venueName: string | null;
  venueShortName: string | null;
  tags: Array<string>;
  authors: Array<Author>;
  pdfPath: string | null;
  sourceUrl: string | null;
}
