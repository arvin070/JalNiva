export type Role =
  | "administrator"
  | "district_officer"
  | "civil_engineer"
  | "gis_analyst"
  | "field_surveyor";

export interface Membership {
  organization_id: string;
  organization_name: string;
  role: Role;
  role_label: string;
  permissions: string[];
}

export interface Me {
  id: string;
  email: string;
  full_name: string;
  phone: string | null;
  designation: string | null;
  department: string | null;
  is_platform_admin: boolean;
  last_login_at: string | null;
  memberships: Membership[];
}

export interface TokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_at: string;
  user: Me;
}
